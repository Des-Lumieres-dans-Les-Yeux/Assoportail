"""HelloAsso integration models — OAuth2 credentials + sync watermark (single row).

Spec 2026-12-09-helloasso-integration §5 P1.3 : le refresh_token rotatif de
l'API HelloAsso v5 est persisté chiffré (MultiFernet, ``ENCRYPTION_KEYS``) —
même pattern que ``google_app_credentials`` / ``gmail_tokens``
(``app/models/email.py``).

Spec §5 P2 (MD-2) : ``helloasso_sync_state`` — watermark anti-backfill
(dernière date de commande importée), ligne unique mis à jour après chaque
run ayant importé au moins une adhésion.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import Date, DateTime, Integer, Text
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
