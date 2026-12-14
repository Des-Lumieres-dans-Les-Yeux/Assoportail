"""Treasury models — Transaction and Tag."""

from __future__ import annotations

from datetime import UTC, datetime
from datetime import date as date_type
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

if TYPE_CHECKING:
    from app.models.user import User


# Many-to-many: Transaction ↔ Tag
transaction_tags = Table(
    "transaction_tags",
    db.Model.metadata,
    Column(
        "transaction_id",
        Integer,
        ForeignKey("transactions.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "tag_id",
        Integer,
        ForeignKey("tags.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class TransactionType(StrEnum):
    INCOME = "income"
    EXPENSE = "expense"


class TransactionSource(StrEnum):
    MANUAL = "manual"
    EVENT = "event"
    EXPENSE = "expense"
    DONATION = "donation"
    MEMBERSHIP = "membership"
    # Spec 2026-12-11-helloasso-p3-dons MD-2 : dons importés de HelloAsso.
    # Volontairement HORS _CERFA_SOURCES (décision CERFA §8 : les CERFA des
    # dons HelloAsso sont déjà générés par HelloAsso).
    HELLOASSO = "helloasso"


class Tag(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """A label that can be applied to transactions for categorisation.

    Attributes:
        id: Primary key.
        label: Short display name.
        color: Hex color code (e.g. ``#3498db``).
    """

    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    color: Mapped[str] = mapped_column(String(7), nullable=False, default="#6c757d")

    transactions: Mapped[list[Transaction]] = relationship(
        "Transaction", secondary=transaction_tags, back_populates="tags"
    )

    def __repr__(self) -> str:
        return f"<Tag {self.label!r}>"


class Transaction(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """A financial transaction (income or expense).

    Attributes:
        id: Primary key.
        type: ``income`` or ``expense``.
        amount: Absolute amount in euros (always positive; type determines sign).
        date: Transaction date (no time component).
        description: Free-text description.
        category: Optional free-text category (e.g. "loyer", "carburant").
        created_by_id: FK to the User who recorded the transaction.
        source: Where the transaction originates.
        source_id: Optional ID of the originating entity (event, expense, etc.).
        created_at: Record creation timestamp (UTC).
    """

    __tablename__ = "transactions"
    __auditable__ = True
    # Forme exacte créée par les migrations (la base fait référence).
    __table_args__ = (Index("uq_transactions_cerfa_number", "cerfa_number", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(10), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default=TransactionSource.MANUAL.value
    )
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Référence de commande HelloAsso — clé de dédup de l'import des dons
    # (spec P3 R1/MD-1 : 1 commande Don Processed = 1 Transaction).
    # NULL pour les transactions non importées (manuelles, event, …).
    helloasso_order_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    # Donor information — filled when source = DONATION
    donation_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    donor_first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    donor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    donor_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    donor_zip: Mapped[str | None] = mapped_column(String(10), nullable=True)
    donor_city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    donor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    donor_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Mode de versement d'un don numéraire — coche la case correspondante du CERFA.
    # Valeurs : "especes" | "cheque" | "virement" (virement/prélèvement/carte bancaire).
    donor_payment_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Sequential per-year receipt number "DON-AAAA-NNNNN", assigned on first
    # generation and never reused.
    cerfa_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cerfa_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cerfa_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cerfa_drive_file_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    cerfa_drive_web_link: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_by: Mapped[User | None] = relationship("User", foreign_keys=[created_by_id])
    tags: Mapped[list[Tag]] = relationship(
        "Tag", secondary=transaction_tags, back_populates="transactions", order_by="Tag.label"
    )

    @property
    def signed_amount(self) -> Decimal:
        """Amount with sign: positive for income, negative for expense."""
        if self.type == TransactionType.EXPENSE.value:
            return -self.amount
        return self.amount

    def __repr__(self) -> str:
        return f"<Transaction {self.type} {self.amount}€ on {self.date}>"
