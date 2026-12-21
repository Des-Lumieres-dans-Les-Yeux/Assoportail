"""Document model and junction table factory for file attachments.

All uploaded files are stored outside the webroot under
``UPLOAD_FOLDER/<type>s/<stored_filename>`` and accessed only through the
documents blueprint (which validates authentication before serving).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

if TYPE_CHECKING:
    from app.models.user import User


class DocumentType(StrEnum):
    INVOICE = "invoice"
    PHOTO = "photo"
    VIDEO = "video"
    REPORT = "report"
    CONTRACT = "contract"
    CERFA = "cerfa"
    MACHINE = "machine"
    RECEIPT = "receipt"
    OTHER = "other"


# Droit requis pour ouvrir un document selon son type (valeurs de
# ``UserPermission``) ; type absent → au moins une catégorie accordée (photos,
# vidéos et comptes rendus s'affichent dans plusieurs modules).
_DOCUMENT_TYPE_PERMISSIONS: dict[str, str] = {
    DocumentType.INVOICE.value: "treasury",
    DocumentType.RECEIPT.value: "treasury",
    DocumentType.CERFA.value: "treasury",
    DocumentType.CONTRACT.value: "centers",
    DocumentType.MACHINE.value: "machines",
}


# ---------------------------------------------------------------------------
# Junction table factory
# ---------------------------------------------------------------------------


def make_document_junction_table(
    table_name: str,
    fk_col: str,
    fk_table: str,
) -> Table:
    """Return a many-to-many junction table linking an entity to Documents.

    Args:
        table_name: SQL table name (e.g. ``"event_documents"``).
        fk_col: Column name for the entity FK (e.g. ``"event_id"``).
        fk_table: Referenced table name (e.g. ``"events"``).

    Returns:
        A SQLAlchemy :class:`~sqlalchemy.Table` instance registered on the
        shared metadata.
    """
    return Table(
        table_name,
        db.Model.metadata,
        Column(
            fk_col,
            Integer,
            ForeignKey(f"{fk_table}.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        Column(
            "document_id",
            Integer,
            ForeignKey("documents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )


# ---------------------------------------------------------------------------
# Junction tables — one per associated entity
# ---------------------------------------------------------------------------

event_documents = make_document_junction_table("event_documents", "event_id", "events")
machine_documents = make_document_junction_table("machine_documents", "machine_id", "machines")
center_documents = make_document_junction_table("center_documents", "center_id", "centers")
meeting_documents = make_document_junction_table("meeting_documents", "meeting_id", "meetings")
expense_documents = make_document_junction_table("expense_documents", "expense_id", "expenses")
maintenance_documents = make_document_junction_table(
    "maintenance_documents", "maintenance_record_id", "maintenance_records"
)
center_feedback_documents = make_document_junction_table(
    "center_feedback_documents", "center_feedback_id", "center_feedbacks"
)
task_documents = make_document_junction_table("task_documents", "task_id", "tasks")


# ---------------------------------------------------------------------------
# Document model
# ---------------------------------------------------------------------------


class Document(db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """An uploaded file (image, video, PDF, contract, etc.).

    Attributes:
        id: Primary key.
        original_filename: The user-supplied filename (display only, not used for storage).
        stored_filename: The sanitised filename on disk (convention: YYYY-MM-DD_<type>_<slug>.ext).
        type: Document category enum.
        category: Optional free-text category tag.
        mime_type: Detected MIME type.
        size_bytes: File size in bytes.
        uploaded_by_id: FK to the User who uploaded the file.
        uploaded_at: Upload timestamp (UTC).
        description: Optional description.
        deleted_at: Soft-delete timestamp (UTC); None while the document is live.
        deleted_by_id: FK to the User who moved the document to the trash (nullable).
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False, default=DocumentType.OTHER.value)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    drive_file_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    drive_web_link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    deleted_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    uploaded_by: Mapped[User | None] = relationship("User", foreign_keys=[uploaded_by_id])
    deleted_by: Mapped[User | None] = relationship("User", foreign_keys=[deleted_by_id])

    @property
    def subdir(self) -> str:
        """Subdirectory under UPLOAD_FOLDER where this file is stored."""
        return {
            DocumentType.PHOTO.value: "photos",
            DocumentType.VIDEO.value: "videos",
            DocumentType.INVOICE.value: "invoices",
            DocumentType.REPORT.value: "reports",
            DocumentType.CONTRACT.value: "contracts",
            DocumentType.CERFA.value: "cerfas",
            DocumentType.MACHINE.value: "machines",
            DocumentType.RECEIPT.value: "receipts",
            DocumentType.OTHER.value: "documents",
        }.get(self.type, "documents")

    def can_be_viewed_by(self, user: User) -> bool:
        """True si *user* peut ouvrir ce fichier.

        Pièces financières (factures, justificatifs, reçus fiscaux) : droit
        trésorerie ; conventions : droit centres ; documents de machine : droit
        machines ; autres types : au moins une catégorie accordée au rôle. Le
        déposant voit toujours ce qu'il a déposé ; le bureau voit tout.
        """
        if user is None or not user.is_authenticated or not user.is_active:
            return False
        if user.is_bureau or (self.uploaded_by_id is not None and self.uploaded_by_id == user.id):
            return True
        required = _DOCUMENT_TYPE_PERMISSIONS.get(self.type)
        if required is None:
            return bool(user.effective_permissions)
        return user.has_permission(required)

    def __repr__(self) -> str:
        return f"<Document {self.original_filename!r} type={self.type}>"
