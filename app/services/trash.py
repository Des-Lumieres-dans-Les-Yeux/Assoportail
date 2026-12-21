"""Helpers for the content trash panel (soft-deleted items).

Spec 2026-12-20-corbeille-contenu (R5/R6): grouped listing of trashed
documents, social post images and guestbook entries for the navbar panel,
plus the retention window shared with the purge task.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime

from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models.center import CenterFeedback
from app.models.document import Document
from app.models.social import SocialPostImage
from app.models.tombola import Tombola, tombola_documents

# MD-1: 30-day retention (diggypaper convention), shared with the purge task.
TRASH_RETENTION_DAYS = 30

KIND_DOCUMENT = "document"
KIND_SOCIAL = "social"
KIND_FEEDBACK = "feedback"


@dataclasses.dataclass(frozen=True)
class TrashItem:
    """One trashed element as displayed in the panel.

    Attributes:
        kind: Restorable type — ``document``, ``social`` or ``feedback``.
        item_id: Primary key of the trashed row.
        label: Displayed name (filename, or submitter name for a testimonial).
        context: « Tombola X » for a document linked to a tombola gallery, else None.
        deleted_by: Display name of the user who trashed it, or None.
        deleted_at: Soft-delete timestamp (UTC).
    """

    kind: str
    item_id: int
    label: str
    context: str | None
    deleted_by: str | None
    deleted_at: datetime


@dataclasses.dataclass(frozen=True)
class TrashPanel:
    """Grouped trashed items + total count.

    Attributes:
        sections: Non-empty ``(heading, items)`` pairs ordered
            Documents / Social / Témoignages.
        count: Total number of trashed items across sections.
    """

    sections: list[tuple[str, list[TrashItem]]]
    count: int


def _deleted_by_name(obj: Document | SocialPostImage | CenterFeedback) -> str | None:
    """Return the display name of the user who trashed *obj*, if still known."""
    user = obj.deleted_by
    return user.full_name if user is not None else None


def get_trash_panel() -> TrashPanel:
    """Collect every trashed document, social image and guestbook entry.

    Returns:
        A :class:`TrashPanel` ready to render ``trash/_panel.html``.
    """
    docs = db.session.scalars(
        db.select(Document)
        .where(Document.deleted_at.is_not(None))
        .options(selectinload(Document.deleted_by))
        .order_by(Document.deleted_at.desc())
    ).all()

    # « Tombola X » context for documents linked to a tombola gallery.
    tombola_names: dict[int, str] = {}
    doc_ids = [d.id for d in docs]
    if doc_ids:
        rows = db.session.execute(
            db.select(Tombola.name, tombola_documents.c.document_id)
            .join(tombola_documents, tombola_documents.c.tombola_id == Tombola.id)
            .where(tombola_documents.c.document_id.in_(doc_ids))
        ).all()
        for name, doc_id in rows:
            tombola_names.setdefault(doc_id, name)

    doc_items = [
        TrashItem(
            kind=KIND_DOCUMENT,
            item_id=d.id,
            label=d.original_filename,
            context=f"Tombola {tombola_names[d.id]}" if d.id in tombola_names else None,
            deleted_by=_deleted_by_name(d),
            deleted_at=d.deleted_at,
        )
        for d in docs
    ]

    images = db.session.scalars(
        db.select(SocialPostImage)
        .where(SocialPostImage.deleted_at.is_not(None))
        .options(selectinload(SocialPostImage.deleted_by))
        .order_by(SocialPostImage.deleted_at.desc())
    ).all()
    image_items = [
        TrashItem(
            kind=KIND_SOCIAL,
            item_id=i.id,
            label=i.original_filename,
            context=None,
            deleted_by=_deleted_by_name(i),
            deleted_at=i.deleted_at,
        )
        for i in images
    ]

    feedbacks = db.session.scalars(
        db.select(CenterFeedback)
        .where(CenterFeedback.deleted_at.is_not(None))
        .options(selectinload(CenterFeedback.deleted_by))
        .order_by(CenterFeedback.deleted_at.desc())
    ).all()
    feedback_items = [
        TrashItem(
            kind=KIND_FEEDBACK,
            item_id=f.id,
            label=f.submitted_by,
            context=None,
            deleted_by=_deleted_by_name(f),
            deleted_at=f.deleted_at,
        )
        for f in feedbacks
    ]

    sections = [
        (heading, items)
        for heading, items in (
            ("Documents", doc_items),
            ("Social", image_items),
            ("Témoignages", feedback_items),
        )
        if items
    ]
    count = len(doc_items) + len(image_items) + len(feedback_items)
    return TrashPanel(sections=sections, count=count)
