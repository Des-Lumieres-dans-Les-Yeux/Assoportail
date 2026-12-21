"""Periodic purge of the content trash (spec 2026-12-20-corbeille-contenu R6).

Items trashed longer than ``TRASH_RETENTION_DAYS`` (MD-1: 30 days) are
permanently deleted: database rows, files on disk and — best effort — their
Google Drive copies. Runs daily at ~04:00 (MD-3).
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta

from app.services.trash import TRASH_RETENTION_DAYS
from app.tasks import celery

logger = logging.getLogger(__name__)


def _disk_path(upload_folder: str, subdir: str, stored: str) -> str | None:
    """Return the real path of *stored* under *upload_folder*, or None if it escapes."""
    root = os.path.realpath(upload_folder)
    path = os.path.realpath(os.path.join(root, subdir, stored))
    return path if path.startswith(root + os.sep) else None


@celery.task(name="tasks.purge_trash", time_limit=600, soft_time_limit=570)
def purge_trash() -> int:
    """Permanently delete trash items older than the retention window.

    Files are removed after a successful commit (a commit failure must never
    leave missing files behind live rows); Drive deletion is best effort — a
    Drive failure does not block the local purge (R6).

    Returns:
        Number of items purged (documents + social images + guestbook entries).
    """
    from flask import current_app

    from app.extensions import db
    from app.models.center import CenterFeedback
    from app.models.document import Document
    from app.models.social import SocialPostImage
    from app.models.tombola import tombola_documents

    cutoff = datetime.now(UTC) - timedelta(days=TRASH_RETENTION_DAYS)
    upload_folder = current_app.config["UPLOAD_FOLDER"]

    # Capture file paths before deleting rows (the session expires on commit).
    disk_files: list[str] = []
    drive_ids: list[str] = []

    docs = db.session.scalars(db.select(Document).where(Document.deleted_at < cutoff)).all()
    for doc in docs:
        path = _disk_path(upload_folder, doc.subdir, doc.stored_filename)
        if path:
            disk_files.append(path)
        if doc.drive_file_id:
            drive_ids.append(doc.drive_file_id)
        # Junction rows are kept until purge (R2) — remove them explicitly.
        db.session.execute(
            tombola_documents.delete().where(tombola_documents.c.document_id == doc.id)
        )
        db.session.delete(doc)

    images = db.session.scalars(
        db.select(SocialPostImage).where(SocialPostImage.deleted_at < cutoff)
    ).all()
    for img in images:
        original = _disk_path(
            upload_folder, os.path.join("social", "originals"), img.stored_filename
        )
        if original:
            disk_files.append(original)
        for processed in img.processed_images:
            proc_path = _disk_path(
                upload_folder,
                os.path.join("social", "processed", str(img.post_id)),
                processed.stored_filename,
            )
            if proc_path:
                disk_files.append(proc_path)
        # cascade="all, delete-orphan" removes the processed-image rows too.
        db.session.delete(img)

    feedbacks = db.session.scalars(
        db.select(CenterFeedback).where(CenterFeedback.deleted_at < cutoff)
    ).all()
    for fb in feedbacks:
        db.session.delete(fb)

    removed = len(docs) + len(images) + len(feedbacks)
    db.session.commit()

    # Best-effort file removal after a successful commit.
    for path in disk_files:
        try:
            os.remove(path)
        except OSError as exc:
            logger.warning("Could not remove purged file %s: %s", path, exc)

    # Drive is best effort: a failure must not block the local purge (R6).
    for file_id in drive_ids:
        try:
            from app.services.drive import DriveService

            DriveService.from_db().delete_file(file_id)
        except Exception as exc:
            logger.warning("Could not delete Drive file %s: %s", file_id, exc)

    return removed
