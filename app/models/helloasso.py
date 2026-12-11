"""HelloAsso integration models — OAuth2 credentials + sync watermark (single row).

Spec 2026-12-09-helloasso-integration §5 P1.3 : le refresh_token rotatif de
l'API HelloAsso v5 est persisté chiffré (MultiFernet, ``ENCRYPTION_KEYS``) —
même pattern que ``google_app_credentials`` / ``gmail_tokens``
(``app/models/email.py``).

Spec §5 P2 (MD-2) : ``helloasso_sync_state`` — watermark anti-backfill
(dernière date de commande importée), ligne unique mis à jour après chaque
run ayant importé au moins une adhésion.

Spec 2026-12-10-rbac-soutiens : ``helloasso_settings`` (réglages métier
portail, ligne unique id=1 — décision 2-a) et ``helloasso_pending_items``
(R7 — items de synchro non importés, persistés pour qualification bureau).
L'ancienne table ``helloasso_supporters`` (« soutien sans compte », P2b-1)
est remplacée par le chemin unique R3 et supprimée (migration 0052).
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    Integer,
    Numeric,
    String,
    Text,
)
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


class HelloAssoPendingReason(enum.StrEnum):
    """Why a sync item was NOT imported (spec 2026-12-10-rbac-soutiens R7)."""

    AMBIGUOUS_ORDER = "ambiguous_order"
    MALFORMED = "malformed"


class HelloAssoPendingStatus(enum.StrEnum):
    """Lifecycle of a persisted pending item — qualified/dismissed rows are
    never deleted (audit trail, spec R7)."""

    PENDING = "pending"
    QUALIFIED = "qualified"
    DISMISSED = "dismissed"


class HelloAssoPendingItem(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """Item de synchro HelloAsso NON importé, persisté pour qualification R7.

    Deux raisons d'être skippé (``HelloAssoPendingReason``) : commande à
    plusieurs bénéficiaires sans email distinguable (``ambiguous_order``) ou
    item sans email identifiable / malformé (``malformed``). Le bureau
    qualifie chaque ligne via le panel « Qualification HelloAsso » :
    assignation à un compte existant ou création d'un nouveau membre.
    Dédup par ``helloasso_item_id`` (unique — même clé que ``Membership``) ;
    ``status`` ∈ pending → qualified|dismissed (jamais de suppression).

    Attributes:
        id: Primary key.
        helloasso_item_id: Id de l'item API HelloAsso — clé de dédup (unique).
        helloasso_order_id: Commande parente (informative, indexée).
        first_name / last_name: Bénéficiaire d'après ``item.user`` (nullable :
            item sans utilisateur identifiable).
        amount: Montant en EUR (même type que ``Membership.amount``).
        order_date: Date de commande HelloAsso.
        item_name: Libellé du produit (sert au rôle suggéré à la qualification).
        reason: Pourquoi l'item n'a pas été importé automatiquement.
        status: Cycle de vie — pending → qualified|dismissed.
        created_at: Horodatage de la persistance (UTC).
    """

    __tablename__ = "helloasso_pending_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    helloasso_item_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    helloasso_order_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    item_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[HelloAssoPendingReason] = mapped_column(
        Enum(
            HelloAssoPendingReason,
            name="helloasso_pending_reason",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
    )
    status: Mapped[HelloAssoPendingStatus] = mapped_column(
        Enum(
            HelloAssoPendingStatus,
            name="helloasso_pending_status",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=HelloAssoPendingStatus.PENDING,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )

    def __repr__(self) -> str:
        return (
            f"<HelloAssoPendingItem item={self.helloasso_item_id} "
            f"order={self.helloasso_order_id} status={self.status.value}>"
        )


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
        renewal_url: URL de la campagne d'adhésion HelloAsso (spec P5 —
            pointage) ; None/vide → bouton profil et ligne d'email masqués.
        updated_at: When the settings were last changed.
    """

    __tablename__ = "helloasso_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sync_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supporter_patterns: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    renewal_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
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
