"""HelloAsso integration models — OAuth2 credentials + sync watermark (single row).

Spec 2026-12-09-helloasso-integration §5 P1.3 : le refresh_token rotatif de
l'API HelloAsso v5 est persisté chiffré (MultiFernet, ``ENCRYPTION_KEYS``) —
même pattern que ``google_app_credentials`` / ``gmail_tokens``
(``app/models/email.py``).

Spec §5 P2 (MD-2) : ``helloasso_sync_state`` — watermark anti-backfill
(dernière date de commande importée), ligne unique mis à jour après chaque
run ayant importé au moins une adhésion.

Spec 2026-12-09-helloasso-p2b-soutiens §1 : ``helloasso_supporters``
(membres de soutien importés SANS compte portail, MD-A) et
``helloasso_settings`` (réglages métier portail, ligne unique id=1 —
décision 2-a : le portail prime sur le ``.env`` pour les règles métier).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db


class HelloAssoCredentials(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """Single-row table holding the HelloAsso OAuth2 refresh token (encrypted).

    Only one row (id=1) should ever exist — replaced on each rotation (le
    refresh_token est rotatif : chaque refresh renvoie un nouveau token,
    spec §3).

    Attributes:
        id: Primary key (always 1).
        refresh_token_encrypted: MultiFernet-encrypted refresh token.
        refresh_expires_at: Documented refresh-token expiry (persistence time
            + 30 days — l'API ne renvoie pas d'expiration pour le refresh).
        updated_at: When the token was last rotated.
    """

    __tablename__ = "helloasso_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    refresh_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    def __repr__(self) -> str:
        return f"<HelloAssoCredentials updated={self.updated_at}>"


class HelloAssoSyncState(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """Single-row table holding the anti-backfill watermark (spec §5 P2, MD-2).

    Only one row (id=1) should ever exist — advanced after each sync run that
    imported at least one membership (never backwards).

    Attributes:
        id: Primary key (always 1).
        last_order_date: Date of the most recent order imported (watermark).
            ``None`` until the first import — ``from_date`` resolution then
            falls back to the ``HELLOASSO_SYNC_FROM`` flag, then the 30-day
            default (MD-3).
        updated_at: When the watermark was last advanced.
    """

    __tablename__ = "helloasso_sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_order_date: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    def __repr__(self) -> str:
        return f"<HelloAssoSyncState last_order_date={self.last_order_date}>"


class HelloAssoSupporter(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """Membre de soutien importé de HelloAsso — SANS compte portail (spec P2b-1).

    L'adhésion 2027 propose deux formules : membre actif (compte portail,
    table ``memberships``) ou membre de soutien (cette table dédiée — MD-A :
    pas de FK nullable vers ``users``). Dédup par ``helloasso_item_id``
    (unique par item côté HelloAsso, MD-E) ; plusieurs items soutien peuvent
    partager une commande (``helloasso_order_id`` indexé, PAS unique).

    Attributes:
        id: Primary key.
        helloasso_item_id: Id de l'item API HelloAsso — clé de dédup (unique).
        helloasso_order_id: Commande parente (indexée, non unique).
        first_name / last_name / email: Bénéficiaire (``item.user`` sinon le
            payeur — même règle que le chemin actif).
        amount: Montant en EUR (même type que ``Membership.amount``).
        order_date: Date de commande HelloAsso.
        started_at: Début de validité = date de commande.
        expires_at: Fin de validité = order_date + 365 j (règle Membership).
        created_at: Horodatage d'import (UTC).
    """

    __tablename__ = "helloasso_supporters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    helloasso_item_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    helloasso_order_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[date] = mapped_column(Date, nullable=False)
    expires_at: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    def __repr__(self) -> str:
        return f"<HelloAssoSupporter item={self.helloasso_item_id} order={self.helloasso_order_id}>"


class HelloAssoSettings(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """Single-row table holding the portal HelloAsso business settings (spec P2b-1 R3).

    Réglages saisis en portail (décision 2-a) — les credentials OAuth2 restent
    dans le ``.env`` du serveur, jamais en base. Always exactly one row
    (id=1) : use ``HelloAssoSettings.get()`` to retrieve or auto-create it
    (pattern ``AssociationConfig.get()``).

    Attributes:
        id: Primary key (always 1).
        sync_enabled: False → la tâche ``tasks.sync_helloasso`` skippe (R8).
        supporter_patterns: Liste JSON de sous-chaînes (insensibles à la
            casse, MD-B) identifiant les items « soutien » ; défaut « [] »
            = tout actif (comportement P2 préservé).
        start_date: Date de départ du premier run — prime sur le flag env
            ``HELLOASSO_SYNC_FROM`` (R7) ; None → repli sur l'env.
        updated_at: When the settings were last changed.
    """

    __tablename__ = "helloasso_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sync_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supporter_patterns: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    @classmethod
    def get(cls) -> HelloAssoSettings:
        """Return the singleton settings row, creating it with defaults if absent."""
        row = db.session.get(cls, 1)
        if row is None:
            row = cls(id=1)
            db.session.add(row)
            db.session.flush()
        return row

    def __repr__(self) -> str:
        return f"<HelloAssoSettings sync_enabled={self.sync_enabled}>"
