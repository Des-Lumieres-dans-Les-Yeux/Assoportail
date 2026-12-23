"""Trash bin (soft delete): tests for spec 2026-12-20-corbeille-contenu.

Covers R2 (soft delete on the 4 routes, files kept, no success flash,
``trash_bump`` session flag), R3 (listings exclude trashed items), R5
(restore route + panel helpers/partial), R6 (purge task registration and
effect), R7 (post → images cascade, including trashed images), and R4/R11
(navbar trash rendering: badge, aria, one-shot pop, dropdown panel).
"""

import os
import re
import shutil
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask, render_template
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.center import Center, CenterFeedback
from app.models.document import Document, DocumentType
from app.models.social import (
    SocialPost,
    SocialPostImage,
    SocialPostProcessedImage,
    SocialPostStatus,
)
from app.models.tombola import Tombola, TombolaTicket, tombola_documents
from app.models.user import UserRole
from tests.conftest import UserInfo, set_role_permissions

_PDF_MAGIC = b"%PDF-1.4\n" + b"\x00" * 50
_JPEG_MAGIC = b"\xff\xd8\xff\xe0" + b"\x00" * 50


def _old() -> datetime:
    """A timestamp older than the 30-day retention window."""
    return datetime.now(UTC) - timedelta(days=31)


def _recent() -> datetime:
    """A timestamp inside the retention window."""
    return datetime.now(UTC) - timedelta(days=29)


def _write_file(app: Flask, subdir: str, stored: str, data: bytes = _PDF_MAGIC) -> str:
    """Write a fake uploaded file under UPLOAD_FOLDER and return its path."""
    path = os.path.join(app.config["UPLOAD_FOLDER"], subdir, stored)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def _main_html(html: str) -> str:
    """The ``<main>`` region only: the navbar trash dropdown lists trashed
    item names by design (R4), so listing tests must not scan the whole page."""
    return html[html.index("<main") : html.index("</main>")]


# ---------------------------------------------------------------------------
# Row factory helpers
# ---------------------------------------------------------------------------


def _make_document(
    app: Flask,
    *,
    original: str = "rapport.pdf",
    doc_type: str = DocumentType.OTHER.value,
    with_file: bool = False,
    deleted_at: datetime | None = None,
    deleted_by_id: int | None = None,
    drive_file_id: str | None = None,
) -> int:
    with app.app_context():
        doc = Document(
            original_filename=original,
            stored_filename=f"2026-12-20_{doc_type}_{uuid.uuid4().hex[:8]}.pdf",
            type=doc_type,
            mime_type="application/pdf" if doc_type != DocumentType.PHOTO.value else "image/jpeg",
            size_bytes=len(_PDF_MAGIC),
            deleted_at=deleted_at,
            deleted_by_id=deleted_by_id,
            drive_file_id=drive_file_id,
        )
        _db.session.add(doc)
        _db.session.commit()
        if with_file:
            data = _JPEG_MAGIC if doc_type == DocumentType.PHOTO.value else _PDF_MAGIC
            _write_file(app, doc.subdir, doc.stored_filename, data)
        return doc.id


def _make_tombola(app: Flask, created_by_id: int, name: str = "Tombola test") -> int:
    with app.app_context():
        t = Tombola(name=name, created_by_id=created_by_id)
        _db.session.add(t)
        _db.session.commit()
        return t.id


def _link_tombola_document(app: Flask, tombola_id: int, document_id: int) -> None:
    with app.app_context():
        _db.session.execute(
            tombola_documents.insert().values(tombola_id=tombola_id, document_id=document_id)
        )
        _db.session.commit()


def _make_social_post(app: Flask, created_by_id: int, title: str = "Post test") -> int:
    with app.app_context():
        post = SocialPost(
            title=title,
            body_html="<p>Bonjour</p>",
            status=SocialPostStatus.DRAFT.value,
            created_by_id=created_by_id,
        )
        _db.session.add(post)
        _db.session.commit()
        return post.id


def _make_social_image(
    app: Flask,
    post_id: int,
    *,
    original: str = "photo.jpg",
    with_file: bool = False,
    deleted_at: datetime | None = None,
    deleted_by_id: int | None = None,
) -> int:
    with app.app_context():
        img = SocialPostImage(
            post_id=post_id,
            original_filename=original,
            stored_filename=f"2026-12-20_social_{uuid.uuid4().hex[:8]}.jpg",
            position=0,
            deleted_at=deleted_at,
            deleted_by_id=deleted_by_id,
        )
        _db.session.add(img)
        _db.session.commit()
        if with_file:
            _write_file(app, os.path.join("social", "originals"), img.stored_filename, _JPEG_MAGIC)
        return img.id


def _make_feedback(
    app: Flask,
    *,
    submitted_by: str = "Marie Curie",
    content: str = "Très bien !",
    is_published: bool = False,
    center_id: int | None = None,
    deleted_at: datetime | None = None,
    deleted_by_id: int | None = None,
) -> int:
    with app.app_context():
        fb = CenterFeedback(
            center_id=center_id,
            submitted_by=submitted_by,
            content=content,
            submitted_at=datetime.now(UTC),
            is_published=is_published,
            deleted_at=deleted_at,
            deleted_by_id=deleted_by_id,
        )
        _db.session.add(fb)
        _db.session.commit()
        return fb.id


def _make_center(app: Flask, name: str = "CHU Nord") -> int:
    with app.app_context():
        c = Center(name=name, city="Paris", zip_code="75001", status="active")
        _db.session.add(c)
        _db.session.commit()
        return c.id


@pytest.fixture(autouse=True)
def clean_uploads(app: Flask):
    """Remove test uploads after each test (same pattern as test_documents)."""
    yield
    upload_dir = app.config["UPLOAD_FOLDER"]
    if os.path.isdir(upload_dir):
        shutil.rmtree(upload_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# R2 — the 4 delete routes become soft deletes
# ---------------------------------------------------------------------------


class TestSoftDeleteRoutes:
    def test_document_delete_is_soft(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Row kept with deleted_at/deleted_by_id, file kept, no success flash,
        trash_bump set to the displayed name."""
        doc_id = _make_document(app, original="rapport.pdf", with_file=True)
        resp = bureau_client.post(f"/documents/{doc_id}/delete")
        assert resp.status_code == 302
        with app.app_context():
            doc = _db.session.get(Document, doc_id)
            assert doc is not None, "row must survive a soft delete"
            assert doc.deleted_at is not None
            assert doc.deleted_by_id == bureau_user.id
            path = os.path.join(app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
            assert os.path.isfile(path), "file must be kept until purge"
        # The flag must be read before any page render: R11 consumes it there.
        with bureau_client.session_transaction() as sess:
            assert sess.get("trash_bump") == "rapport.pdf"

    def test_document_delete_has_no_success_flash(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """MD-6: no visible success flash on the documents delete route."""
        doc_id = _make_document(app, original="flash_test.pdf")
        resp = bureau_client.post(f"/documents/{doc_id}/delete", follow_redirects=True)
        assert "Document « flash_test.pdf » supprimé" not in resp.get_data(as_text=True)

    def test_tombola_media_delete_is_soft(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Document soft-deleted, tombola_documents link and file kept."""
        tid = _make_tombola(app, bureau_user.id)
        doc_id = _make_document(
            app,
            original="tombola_photo.jpg",
            doc_type=DocumentType.PHOTO.value,
            with_file=True,
        )
        _link_tombola_document(app, tid, doc_id)
        resp = bureau_client.post(f"/tombola/{tid}/media/{doc_id}/delete")
        assert resp.status_code == 302
        with app.app_context():
            doc = _db.session.get(Document, doc_id)
            assert doc is not None
            assert doc.deleted_at is not None
            assert doc.deleted_by_id == bureau_user.id
            link = _db.session.execute(
                _db.select(tombola_documents).where(
                    tombola_documents.c.document_id == doc_id,
                )
            ).first()
            assert link is not None, "junction row kept until purge"
            path = os.path.join(app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
            assert os.path.isfile(path), "file must be kept until purge"
        # The flag must be read before any page render: R11 consumes it there.
        with bureau_client.session_transaction() as sess:
            assert sess.get("trash_bump") == "tombola_photo.jpg"
        resp2 = bureau_client.post(f"/tombola/{tid}/media/{doc_id}/delete", follow_redirects=True)
        assert "Média supprimé" not in resp2.get_data(as_text=True)

    def test_tombola_media_delete_unlinked_document_404(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Cross-resource guard kept: a document not linked to the tombola → 404."""
        tid = _make_tombola(app, bureau_user.id)
        doc_id = _make_document(app, original="other.pdf")
        resp = bureau_client.post(f"/tombola/{tid}/media/{doc_id}/delete")
        assert resp.status_code == 404

    def test_social_image_delete_is_soft(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Image row and file kept; no success flash; trash_bump set."""
        post_id = _make_social_post(app, bureau_user.id)
        img_id = _make_social_image(app, post_id, original="post_photo.jpg", with_file=True)
        resp = bureau_client.post(f"/social/{post_id}/images/{img_id}/delete")
        assert resp.status_code == 302
        with app.app_context():
            img = _db.session.get(SocialPostImage, img_id)
            assert img is not None
            assert img.deleted_at is not None
            assert img.deleted_by_id == bureau_user.id
            path = os.path.join(
                app.config["UPLOAD_FOLDER"], "social", "originals", img.stored_filename
            )
            assert os.path.isfile(path), "file must be kept until purge"
        # The flag must be read before any page render: R11 consumes it there.
        with bureau_client.session_transaction() as sess:
            assert sess.get("trash_bump") == "post_photo.jpg"
        resp2 = bureau_client.post(
            f"/social/{post_id}/images/{img_id}/delete", follow_redirects=True
        )
        assert "Image retirée" not in resp2.get_data(as_text=True)

    def test_feedback_delete_is_soft(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Feedback row kept with deleted fields; no success flash; trash_bump."""
        fb_id = _make_feedback(app, submitted_by="Jean Test")
        resp = bureau_client.post(f"/centers/feedbacks/{fb_id}/delete")
        assert resp.status_code == 302
        with app.app_context():
            fb = _db.session.get(CenterFeedback, fb_id)
            assert fb is not None
            assert fb.deleted_at is not None
            assert fb.deleted_by_id == bureau_user.id
        # The flag must be read before any page render: R11 consumes it there.
        with bureau_client.session_transaction() as sess:
            assert sess.get("trash_bump") == "Jean Test"
        resp2 = bureau_client.post(f"/centers/feedbacks/{fb_id}/delete", follow_redirects=True)
        assert "Témoignage supprimé" not in resp2.get_data(as_text=True)

    def test_social_image_delete_permission_unchanged(
        self,
        app: Flask,
        auth_client: FlaskClient,
        bureau_user: UserInfo,
    ) -> None:
        """R9: the social delete route keeps UserPermission.SOCIAL (not bureau)."""
        post_id = _make_social_post(app, bureau_user.id, title="Permission test")
        img_id = _make_social_image(app, post_id, original="perm.jpg")

        set_role_permissions(app, UserRole.MEMBER, [])
        resp = auth_client.post(f"/social/{post_id}/images/{img_id}/delete")
        assert resp.status_code == 403, "member without SOCIAL must be refused"

        set_role_permissions(app, UserRole.MEMBER, ["social"])
        resp = auth_client.post(f"/social/{post_id}/images/{img_id}/delete")
        assert resp.status_code == 302, "member with SOCIAL keeps the right to delete"
        with app.app_context():
            img = _db.session.get(SocialPostImage, img_id)
            assert img is not None and img.deleted_at is not None


# ---------------------------------------------------------------------------
# R3 — listings exclude trashed items (one test per surface)
# ---------------------------------------------------------------------------


class TestListingsExcludeTrashed:
    def test_document_gallery_excludes_trashed(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        _make_document(app, original="keep_me.pdf")
        _make_document(app, original="toss_me.pdf", deleted_at=_old())
        html = _main_html(bureau_client.get("/documents/").get_data(as_text=True))
        assert "keep_me.pdf" in html
        assert "toss_me.pdf" not in html

    def test_download_404_for_trashed_document(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        doc_id = _make_document(app, original="gone.pdf", with_file=True, deleted_at=_old())
        resp = bureau_client.get(f"/documents/{doc_id}")
        assert resp.status_code == 404

    def test_tombola_gallery_excludes_trashed_media(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        tid = _make_tombola(app, bureau_user.id)
        # The Médias card only renders when the tombola has at least one
        # ticket (existing template structure: {% if ticket_count > 0 %}).
        with app.app_context():
            _db.session.add(TombolaTicket(tombola_id=tid, email="billet@test.fr"))
            _db.session.commit()
        keep_id = _make_document(app, original="visible.jpg", doc_type=DocumentType.PHOTO.value)
        toss_id = _make_document(
            app,
            original="cache.jpg",
            doc_type=DocumentType.PHOTO.value,
            deleted_at=_old(),
        )
        _link_tombola_document(app, tid, keep_id)
        _link_tombola_document(app, tid, toss_id)
        html = _main_html(bureau_client.get(f"/tombola/{tid}").get_data(as_text=True))
        assert "visible.jpg" in html
        assert "cache.jpg" not in html

    def test_social_detail_excludes_trashed_image(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        post_id = _make_social_post(app, bureau_user.id)
        _make_social_image(app, post_id, original="keep_img.jpg")
        _make_social_image(app, post_id, original="toss_img.jpg", deleted_at=_old())
        html = _main_html(bureau_client.get(f"/social/{post_id}").get_data(as_text=True))
        assert "keep_img.jpg" in html
        assert "toss_img.jpg" not in html

    def test_social_image_serve_404_for_trashed(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        post_id = _make_social_post(app, bureau_user.id)
        img_id = _make_social_image(app, post_id, original="served.jpg", deleted_at=_old())
        resp = bureau_client.get(f"/social/images/{img_id}/serve")
        assert resp.status_code == 404

    def test_social_gallery_picker_excludes_trashed_documents(
        self, app: Flask, auth_client: FlaskClient
    ) -> None:
        _make_document(app, original="picker_keep.jpg", doc_type=DocumentType.PHOTO.value)
        _make_document(
            app,
            original="picker_toss.jpg",
            doc_type=DocumentType.PHOTO.value,
            deleted_at=_old(),
        )
        html = auth_client.get("/social/gallery-picker").get_data(as_text=True)
        assert "picker_keep.jpg" in html
        assert "picker_toss.jpg" not in html

    def test_center_guestbook_excludes_trashed_feedback(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        cid = _make_center(app)
        _make_feedback(
            app,
            submitted_by="Active Marie",
            content="CONTENU-ACTIF-UNIQUE",
            is_published=True,
            center_id=cid,
        )
        _make_feedback(
            app,
            submitted_by="Trashed Jean",
            content="CONTENU-CORBEILLE-UNIQUE",
            is_published=True,
            center_id=cid,
            deleted_at=_old(),
        )
        html = bureau_client.get(f"/centers/{cid}/guestbook").get_data(as_text=True)
        assert "CONTENU-ACTIF-UNIQUE" in html
        assert "CONTENU-CORBEILLE-UNIQUE" not in html

    def test_global_guestbook_excludes_trashed_feedback(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        _make_feedback(
            app, submitted_by="Global Active", content="GLOBAL-ACTIF-UNIQUE", is_published=True
        )
        _make_feedback(
            app,
            submitted_by="Global Trashed",
            content="GLOBAL-CORBEILLE-UNIQUE",
            is_published=True,
            deleted_at=_old(),
        )
        html = bureau_client.get("/centers/guestbook").get_data(as_text=True)
        assert "GLOBAL-ACTIF-UNIQUE" in html
        assert "GLOBAL-CORBEILLE-UNIQUE" not in html


# ---------------------------------------------------------------------------
# R5 — restore route + panel helpers/partial
# ---------------------------------------------------------------------------


class TestRestore:
    def test_restore_document_success(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        doc_id = _make_document(
            app, original="restore_me.pdf", deleted_at=_old(), deleted_by_id=bureau_user.id
        )
        resp = bureau_client.post(f"/trash/restore/document/{doc_id}")
        assert resp.status_code == 302
        with app.app_context():
            doc = _db.session.get(Document, doc_id)
            assert doc.deleted_at is None
            assert doc.deleted_by_id is None
        html = bureau_client.get("/documents/").get_data(as_text=True)
        assert "restore_me.pdf" in html, "restored document must reappear"

    def test_restore_social_image_success(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        post_id = _make_social_post(app, bureau_user.id)
        img_id = _make_social_image(app, post_id, original="back.jpg", deleted_at=_old())
        resp = bureau_client.post(f"/trash/restore/social/{img_id}")
        assert resp.status_code == 302
        with app.app_context():
            img = _db.session.get(SocialPostImage, img_id)
            assert img.deleted_at is None
        html = bureau_client.get(f"/social/{post_id}").get_data(as_text=True)
        assert "back.jpg" in html

    def test_restore_feedback_success(self, app: Flask, bureau_client: FlaskClient) -> None:
        fb_id = _make_feedback(app, submitted_by="Restauré Profond", deleted_at=_old())
        resp = bureau_client.post(f"/trash/restore/feedback/{fb_id}")
        assert resp.status_code == 302
        with app.app_context():
            fb = _db.session.get(CenterFeedback, fb_id)
            assert fb.deleted_at is None
            assert fb.deleted_by_id is None

    def test_restore_orphan_social_image_flashes_error(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """MD-5: an image whose post was hard-deleted is not restorable."""
        post_id = _make_social_post(app, bureau_user.id)
        img_id = _make_social_image(app, post_id, original="orphan.jpg")
        with app.app_context():
            img = _db.session.get(SocialPostImage, img_id)
            _db.session.delete(img)  # simulate the post cascade
            _db.session.commit()
        resp = bureau_client.post(f"/trash/restore/social/{img_id}", follow_redirects=True)
        assert resp.status_code == 200
        assert "introuvable" in resp.get_data(as_text=True)

    def test_restore_item_not_in_trash_reports_it(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        doc_id = _make_document(app, original="active_doc.pdf")
        resp = bureau_client.post(f"/trash/restore/document/{doc_id}", follow_redirects=True)
        assert resp.status_code == 200
        assert "pas dans la corbeille" in resp.get_data(as_text=True)

    def test_restore_htmx_renders_panel(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """HX-Request → the panel partial is rendered (item restored, row gone)."""
        doc_a = _make_document(app, original="alpha.pdf", deleted_at=_old())
        _make_document(app, original="beta.pdf", deleted_at=_old())
        resp = bureau_client.post(
            f"/trash/restore/document/{doc_a}", headers={"HX-Request": "true"}
        )
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "alpha.pdf" not in html
        assert "beta.pdf" in html
        assert "Restaurer" in html
        assert "Conservés 30 jours puis supprimés définitivement." in html
        with app.app_context():
            assert _db.session.get(Document, doc_a).deleted_at is None

    def test_restore_requires_bureau(self, app: Flask, auth_client: FlaskClient) -> None:
        doc_id = _make_document(app, original="secret.pdf", deleted_at=_old())
        resp = auth_client.post(f"/trash/restore/document/{doc_id}")
        assert resp.status_code == 403

    def test_restore_unknown_kind_404(self, bureau_client: FlaskClient) -> None:
        resp = bureau_client.post("/trash/restore/widget/1")
        assert resp.status_code == 404


class TestTrashPanel:
    def test_panel_groups_items_with_context_and_count(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        from app.services.trash import get_trash_panel

        tid = _make_tombola(app, bureau_user.id, name="Randonnée 2026")
        doc_id = _make_document(
            app,
            original="affiche.pdf",
            deleted_at=_old(),
            deleted_by_id=bureau_user.id,
        )
        _link_tombola_document(app, tid, doc_id)
        post_id = _make_social_post(app, bureau_user.id)
        _make_social_image(
            app,
            post_id,
            original="social_photo.jpg",
            deleted_at=_old(),
            deleted_by_id=bureau_user.id,
        )
        _make_feedback(
            app,
            submitted_by="Témoing Anonyme",
            deleted_at=_old(),
            deleted_by_id=bureau_user.id,
        )
        with app.app_context():
            panel = get_trash_panel()
        assert panel.count == 3
        headings = [heading for heading, _items in panel.sections]
        assert headings == ["Documents", "Social", "Témoignages"]
        sections = dict(panel.sections)
        doc_item = sections["Documents"][0]
        assert doc_item.label == "affiche.pdf"
        assert doc_item.context == "Tombola Randonnée 2026"
        assert doc_item.deleted_by == bureau_user.full_name
        assert doc_item.kind == "document"
        social_item = sections["Social"][0]
        assert social_item.label == "social_photo.jpg"
        assert social_item.context is None
        fb_item = sections["Témoignages"][0]
        assert fb_item.label == "Témoing Anonyme"

    def test_panel_omits_empty_sections_and_shows_empty_state(self, app: Flask) -> None:
        from app.services.trash import get_trash_panel

        with app.app_context():
            panel = get_trash_panel()
            assert panel.count == 0
            assert panel.sections == []
            html = render_template("trash/_panel.html", panel=panel)
        assert "La corbeille est vide." in html


# ---------------------------------------------------------------------------
# R6 — purge task
# ---------------------------------------------------------------------------


class TestPurgeTask:
    def test_purge_task_registered_and_beat_scheduled(self) -> None:
        """Every new task must be registered (include) and scheduled (beat)."""
        from celery.schedules import crontab

        import app.tasks.trash  # noqa: F401 — registers the task on the default app
        from app.tasks import celery

        assert "tasks.purge_trash" in celery.tasks
        assert "app.tasks.trash" in celery.conf.include
        entry = celery.conf.beat_schedule["purge-trash"]
        assert entry["task"] == "tasks.purge_trash"
        assert isinstance(entry["schedule"], crontab)
        assert entry["schedule"].hour == {4}

    def test_purge_removes_expired_items_and_files(self, app: Flask, bureau_user: UserInfo) -> None:
        from app.tasks.trash import purge_trash

        tid = _make_tombola(app, bureau_user.id)
        old_doc = _make_document(app, original="old.pdf", with_file=True, deleted_at=_old())
        _link_tombola_document(app, tid, old_doc)
        recent_doc = _make_document(
            app, original="recent.pdf", with_file=True, deleted_at=_recent()
        )
        post_id = _make_social_post(app, bureau_user.id)
        old_img = _make_social_image(
            app, post_id, original="old.jpg", with_file=True, deleted_at=_old()
        )
        with app.app_context():
            img = _db.session.get(SocialPostImage, old_img)
            img_stored = img.stored_filename
            original_path = os.path.join(
                app.config["UPLOAD_FOLDER"], "social", "originals", img_stored
            )
            processed = SocialPostProcessedImage(
                post_image_id=old_img,
                platform="wordpress",
                stored_filename="proc-old.jpg",
                width=100,
                height=100,
                size_bytes=10,
                mime_type="image/jpeg",
            )
            _db.session.add(processed)
            _db.session.commit()
            processed_id = processed.id
            processed_path = os.path.join(
                app.config["UPLOAD_FOLDER"], "social", "processed", str(post_id), "proc-old.jpg"
            )
            os.makedirs(os.path.dirname(processed_path), exist_ok=True)
            with open(processed_path, "wb") as fh:
                fh.write(_JPEG_MAGIC)
            old_doc_row = _db.session.get(Document, old_doc)
            old_doc_stored = old_doc_row.stored_filename
            old_doc_subdir = old_doc_row.subdir
            recent_doc_row = _db.session.get(Document, recent_doc)
            recent_stored = recent_doc_row.stored_filename
            recent_subdir = recent_doc_row.subdir
        old_fb = _make_feedback(app, submitted_by="Purge Moi", deleted_at=_old())

        with app.app_context():
            removed = purge_trash.run()

        assert removed == 3  # old document + old image + old feedback
        with app.app_context():
            assert _db.session.get(Document, old_doc) is None
            assert _db.session.get(Document, recent_doc) is not None
            link = _db.session.execute(
                _db.select(tombola_documents).where(tombola_documents.c.document_id == old_doc)
            ).first()
            assert link is None, "junction row must be purged"
            assert _db.session.get(SocialPostImage, old_img) is None
            assert _db.session.get(SocialPostProcessedImage, processed_id) is None
            assert _db.session.get(CenterFeedback, old_fb) is None
            assert not os.path.isfile(
                os.path.join(app.config["UPLOAD_FOLDER"], old_doc_subdir, old_doc_stored)
            )
            assert os.path.isfile(
                os.path.join(app.config["UPLOAD_FOLDER"], recent_subdir, recent_stored)
            ), "recent item's file must be kept"
            assert not os.path.isfile(original_path)
            assert not os.path.isfile(processed_path)

    def test_purge_drive_failure_does_not_block(self, app: Flask) -> None:
        """Drive best-effort: a Drive error must not prevent the local purge."""
        from app.tasks.trash import purge_trash

        doc_id = _make_document(
            app,
            original="drive_old.pdf",
            with_file=True,
            deleted_at=_old(),
            drive_file_id="fake-drive-id",
        )
        with app.app_context():
            doc = _db.session.get(Document, doc_id)
            stored, subdir = doc.stored_filename, doc.subdir
            # No GmailToken row in the test DB → DriveService.from_db raises.
            removed = purge_trash.run()
        assert removed == 1
        with app.app_context():
            assert _db.session.get(Document, doc_id) is None
        assert not os.path.isfile(os.path.join(app.config["UPLOAD_FOLDER"], subdir, stored))


# ---------------------------------------------------------------------------
# R7 — hard-deleting a post takes its images (including trashed) with it
# ---------------------------------------------------------------------------


class TestPostImageCascade:
    def test_hard_delete_post_removes_trashed_images(
        self, app: Flask, bureau_user: UserInfo
    ) -> None:
        post_id = _make_social_post(app, bureau_user.id)
        _make_social_image(app, post_id, original="active.jpg")
        img_id = _make_social_image(app, post_id, original="trashed.jpg", deleted_at=_old())
        with app.app_context():
            processed = SocialPostProcessedImage(
                post_image_id=img_id,
                platform="wordpress",
                stored_filename="proc-trashed.jpg",
                width=10,
                height=10,
                size_bytes=5,
                mime_type="image/jpeg",
            )
            _db.session.add(processed)
            _db.session.commit()
            post = _db.session.get(SocialPost, post_id)
            _db.session.delete(post)
            _db.session.commit()
            remaining_images = _db.session.scalars(
                _db.select(SocialPostImage).where(SocialPostImage.post_id == post_id)
            ).all()
            remaining_processed = _db.session.scalars(_db.select(SocialPostProcessedImage)).all()
        assert remaining_images == []
        assert remaining_processed == []


# ---------------------------------------------------------------------------
# R4/R11: navbar trash rendering (badge, aria, one-shot pop, dropdown)
# ---------------------------------------------------------------------------


def _badge_span(html: str) -> str:
    """Extract the rendered trash badge element (``id="trash-badge"``)."""
    match = re.search(r'<span id="trash-badge".*?</span>', html, re.DOTALL)
    assert match is not None, "the navbar must render the trash badge"
    return match.group(0)


class TestNavbarTrash:
    def test_icon_and_badge_visible_for_bureau(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """R9: bi-trash icon before the profile link, badge counts the items."""
        _make_document(app, original="compte_a.pdf", deleted_at=_old())
        _make_feedback(app, submitted_by="Compte B", deleted_at=_old())
        resp = bureau_client.get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "bi-trash" in html
        assert html.index("bi-trash") < html.index("bi-person-circle")
        assert 'aria-label="Corbeille (2 éléments)"' in html
        badge = _badge_span(html)
        assert "d-none" not in badge
        assert ">2</span>" in badge

    def test_badge_hidden_when_trash_empty(self, bureau_client: FlaskClient) -> None:
        """R9: badge masked at 0, the dropdown shows the empty state."""
        html = bureau_client.get("/").get_data(as_text=True)
        assert 'aria-label="Corbeille (0 éléments)"' in html
        assert "d-none" in _badge_span(html)
        assert "La corbeille est vide." in html

    def test_icon_hidden_for_non_bureau(self, auth_client: FlaskClient) -> None:
        """R9: the trash is bureau-only (MD-2), invisible for a member."""
        html = auth_client.get("/").get_data(as_text=True)
        assert "bi-trash" not in html
        assert "trash-badge" not in html
        assert "Corbeille (" not in html

    def test_bump_flag_pops_once_then_consumed(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """R11: pop class + sr-only announcement on the first render after a
        delete, never replayed on the next render (flag consumed at render)."""
        doc_id = _make_document(app, original="pop_me.pdf")
        bureau_client.post(f"/documents/{doc_id}/delete")
        html = bureau_client.get("/").get_data(as_text=True)
        assert re.search(r'class="bi bi-trash[^"]*trash-pop', html), "the icon must pop"
        assert "trash-pop" in _badge_span(html), "the badge pops with the icon"
        assert 'aria-live="polite"' in html
        assert "« pop_me.pdf » déplacé vers la corbeille." in html
        html2 = bureau_client.get("/").get_data(as_text=True)
        assert "trash-pop" not in html2, "the pop must not replay"
        assert "déplacé vers la corbeille" not in html2

    def test_dropdown_renders_sections_and_restore(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """R4: the dropdown carries the panel partial (sections, restore
        button, retention note) plus the client-side filter."""
        tid = _make_tombola(app, bureau_user.id, name="Hiver 2026")
        doc_id = _make_document(
            app, original="affiche.pdf", deleted_at=_old(), deleted_by_id=bureau_user.id
        )
        _link_tombola_document(app, tid, doc_id)
        post_id = _make_social_post(app, bureau_user.id)
        _make_social_image(app, post_id, original="social_x.jpg", deleted_at=_old())
        _make_feedback(app, submitted_by="Témoin X", deleted_at=_old())
        html = bureau_client.get("/").get_data(as_text=True)
        assert 'data-bs-toggle="dropdown"' in html
        assert 'id="trash-panel"' in html
        for heading in ("Documents", "Social", "Témoignages"):
            assert f'text-secondary mb-1">{heading}</div>' in html
        assert "Tombola Hiver 2026" in html
        assert "Supprimé par" in html
        assert "bi-arrow-counterclockwise" in html
        assert 'aria-label="Restaurer affiche.pdf"' in html
        assert "Conservés 30 jours puis supprimés définitivement." in html
        assert "trash-filter" in html

    def test_restore_swaps_badge_out_of_band(self, app: Flask, bureau_client: FlaskClient) -> None:
        """R5/R11: an HTMX restore decrements the badge via out-of-band swap."""
        doc_a = _make_document(app, original="a.pdf", deleted_at=_old())
        _make_document(app, original="b.pdf", deleted_at=_old())
        resp = bureau_client.post(
            f"/trash/restore/document/{doc_a}", headers={"HX-Request": "true"}
        )
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'hx-swap-oob="true"' in html
        badge = _badge_span(html)
        assert "d-none" not in badge
        assert ">1</span>" in badge
