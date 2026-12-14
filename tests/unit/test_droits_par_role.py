"""Droits par rôle : matrice rôle × catégorie, page bureau, contrôle des pages.

Décisions utilisateur 2026-12-14 :
- « rôle seul » : les droits viennent du rôle (table ``role_permissions``),
  plus de droits individuels par compte ;
- le bureau a toujours tout (colonne non modifiable) ;
- toute page réservée aux comptes connectés vérifie une catégorie ou le rôle
  bureau, sauf les pages communes (tableau de bord, profil, compte) ; une page
  sans droit déclaré est refusée hors bureau.

Données 100 % fictives ; aucun appel réseau.
"""

from __future__ import annotations

import os
import re

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import _COMMON_ENDPOINTS
from app.decorators import (
    bureau_required,
    permission_required,
    view_is_access_controlled,
    view_requires_login,
)
from app.extensions import db as _db
from app.models.document import Document, DocumentType
from app.models.role_permission import (
    EDITABLE_PERMISSIONS,
    RolePermission,
    permissions_for_role,
    save_role_permissions,
)
from app.models.user import MEMBER_DEFAULT_PERMISSIONS, User, UserPermission, UserRole
from tests.conftest import UserInfo

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_user(app: Flask, email: str, role: UserRole) -> int:
    with app.app_context():
        user = User(
            email=email,
            first_name="Compte",
            last_name="Test",
            role=role,
            is_active=True,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        _db.session.add(user)
        _db.session.commit()
        return user.id


def _client(app: Flask, user_id: int) -> FlaskClient:
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return c


def _set_matrix(app: Flask, member: set[str], soutien: set[str]) -> None:
    with app.app_context():
        save_role_permissions({"member": member, "soutien": soutien}, updated_by_id=None)
        _db.session.commit()


def _make_document(
    app: Flask, doc_type: DocumentType, name: str, uploaded_by_id: int | None = None
) -> int:
    with app.app_context():
        folder = os.path.join(app.config["UPLOAD_FOLDER"], Document(type=doc_type.value).subdir)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(b"%PDF-1.4 contenu fictif")
        doc = Document(
            original_filename=name,
            stored_filename=name,
            type=doc_type.value,
            mime_type="application/pdf",
            size_bytes=23,
            uploaded_by_id=uploaded_by_id,
        )
        _db.session.add(doc)
        _db.session.commit()
        return doc.id


@pytest.fixture
def soutien_client(app: Flask) -> FlaskClient:
    return _client(app, _make_user(app, "soutien@test.com", UserRole.SOUTIEN))


# ---------------------------------------------------------------------------
# Détection des protections
# ---------------------------------------------------------------------------


def test_access_controlled_detection(app: Flask) -> None:
    assert view_is_access_controlled(bureau_required(lambda: None))
    assert view_is_access_controlled(permission_required(UserPermission.EVENTS)(lambda: None))
    assert view_is_access_controlled(app.view_functions["events.list_events"])
    assert not view_is_access_controlled(app.view_functions["dashboard.index"])
    assert not view_requires_login(app.view_functions["auth.login"])
    assert not view_requires_login(app.view_functions["centers.sign_document"])


def test_every_login_page_checks_a_right_or_is_common(app: Flask) -> None:
    """Aucune page connectée sans droit déclaré, hors pages communes."""
    unchecked = sorted(
        endpoint
        for endpoint, view in app.view_functions.items()
        if view_requires_login(view)
        and not view_is_access_controlled(view)
        and endpoint not in _COMMON_ENDPOINTS
    )
    assert unchecked == []


# ---------------------------------------------------------------------------
# Matrice
# ---------------------------------------------------------------------------


def test_defaults_without_saved_matrix(app: Flask) -> None:
    with app.app_context():
        assert permissions_for_role(UserRole.MEMBER) == MEMBER_DEFAULT_PERMISSIONS
        assert permissions_for_role(UserRole.SOUTIEN) == frozenset()
        assert permissions_for_role(UserRole.BUREAU) == {p.value for p in UserPermission}


def test_bureau_only_categories_never_granted(app: Flask) -> None:
    _set_matrix(app, {"treasury", "members", "mailing", "events"}, {"treasury"})
    with app.app_context():
        assert permissions_for_role(UserRole.MEMBER) == {"events"}
        assert permissions_for_role(UserRole.SOUTIEN) == frozenset()


def test_member_follows_matrix(app: Flask, auth_client: FlaskClient) -> None:
    assert auth_client.get("/meetings/").status_code == 200
    _set_matrix(app, set(MEMBER_DEFAULT_PERMISSIONS) - {"meetings"}, set())
    assert auth_client.get("/meetings/").status_code == 403
    assert "/meetings/" not in auth_client.get("/").get_data(as_text=True)


def test_soutien_follows_matrix(app: Flask, soutien_client: FlaskClient) -> None:
    assert soutien_client.get("/events/").status_code == 403
    _set_matrix(app, set(MEMBER_DEFAULT_PERMISSIONS), {"events"})
    assert soutien_client.get("/events/").status_code == 200
    assert soutien_client.get("/tasks/").status_code == 403


def test_bureau_keeps_everything(app: Flask, bureau_client: FlaskClient) -> None:
    _set_matrix(app, set(), set())
    for path in ("/events/", "/meetings/", "/tasks/", "/treasury/", "/members/droits"):
        assert bureau_client.get(path).status_code == 200


# ---------------------------------------------------------------------------
# Pages autrefois protégées par la seule connexion
# ---------------------------------------------------------------------------

_FORMER_LOGIN_ONLY = [
    ("/documents/", "documents"),
    ("/centers/", "centers"),
    ("/centers/guestbook", "centers"),
    ("/meetings/", "meetings"),
    ("/events/", "events"),
    ("/tasks/", "tasks"),
    ("/polls/", "polls"),
    ("/machines/", "machines"),
]


@pytest.mark.parametrize("path,perm", _FORMER_LOGIN_ONLY)
def test_page_requires_its_category(app: Flask, auth_client: FlaskClient, path: str, perm: str):
    assert auth_client.get(path).status_code == 200
    _set_matrix(app, set(EDITABLE_PERMISSIONS) - {perm}, set())
    assert auth_client.get(path).status_code == 403


@pytest.mark.parametrize("path,_perm", _FORMER_LOGIN_ONLY)
def test_soutien_refused_by_default(soutien_client: FlaskClient, path: str, _perm: str) -> None:
    assert soutien_client.get(path).status_code == 403


@pytest.mark.parametrize("path", ["/", "/members/profile", "/members/profile/edit"])
def test_common_pages_open_to_soutien(soutien_client: FlaskClient, path: str) -> None:
    assert soutien_client.get(path).status_code == 200


def test_public_pages_open_to_logged_in_soutien(soutien_client: FlaskClient) -> None:
    assert soutien_client.get("/vitrine/").status_code == 200


# ---------------------------------------------------------------------------
# Page « Droits par rôle »
# ---------------------------------------------------------------------------


def test_page_reserved_to_bureau(auth_client: FlaskClient, soutien_client: FlaskClient) -> None:
    assert auth_client.get("/members/droits").status_code == 403
    assert soutien_client.get("/members/droits").status_code == 403


def test_page_shows_matrix(bureau_client: FlaskClient) -> None:
    body = bureau_client.get("/members/droits").get_data(as_text=True)
    assert "Droits par rôle" in body
    assert 'name="perm-member-events"' in body
    assert 'name="perm-soutien-events"' in body
    assert "Réservé au bureau" in body
    assert 'name="perm-member-treasury"' not in body
    member_events = re.search(r'<input[^>]*name="perm-member-events"[^>]*>', body, re.S)
    soutien_events = re.search(r'<input[^>]*name="perm-soutien-events"[^>]*>', body, re.S)
    assert member_events is not None and "checked" in member_events.group(0)
    assert soutien_events is not None and "checked" not in soutien_events.group(0)


def test_page_saves_matrix(app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo) -> None:
    resp = bureau_client.post(
        "/members/droits",
        data={
            "perm-member-events": "on",
            "perm-member-tasks": "on",
            "perm-member-treasury": "on",
            "perm-soutien-polls": "on",
        },
    )
    assert resp.status_code == 302
    with app.app_context():
        rows = {r.role: r for r in _db.session.scalars(_db.select(RolePermission)).all()}
        assert sorted(rows["member"].permissions) == ["events", "tasks"]
        assert rows["soutien"].permissions == ["polls"]
        assert rows["member"].updated_by_id == bureau_user.id
        assert "bureau" not in rows
    page = bureau_client.get("/members/droits").get_data(as_text=True)
    assert "Dernière modification" in page


def test_saving_takes_effect_on_next_request(
    app: Flask, bureau_client: FlaskClient, auth_client: FlaskClient
) -> None:
    assert auth_client.get("/polls/").status_code == 200
    bureau_client.post("/members/droits", data={"perm-member-events": "on"})
    assert auth_client.get("/polls/").status_code == 403
    assert auth_client.get("/events/").status_code == 200


def test_member_form_has_no_individual_permissions(bureau_client: FlaskClient) -> None:
    body = bureau_client.get("/members/new").get_data(as_text=True)
    assert 'name="permissions"' not in body
    assert "Droits par rôle" in body


# ---------------------------------------------------------------------------
# Documents : accès par type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doc_type", [DocumentType.INVOICE, DocumentType.RECEIPT, DocumentType.CERFA]
)
def test_financial_documents_reserved_to_bureau(
    app: Flask, auth_client: FlaskClient, bureau_client: FlaskClient, doc_type: DocumentType
) -> None:
    doc_id = _make_document(app, doc_type, f"droits_{doc_type.value}.pdf")
    assert auth_client.get(f"/documents/{doc_id}").status_code == 403
    assert bureau_client.get(f"/documents/{doc_id}").status_code == 200


def test_contract_follows_centers_category(app: Flask, auth_client: FlaskClient) -> None:
    doc_id = _make_document(app, DocumentType.CONTRACT, "droits_convention.pdf")
    assert auth_client.get(f"/documents/{doc_id}").status_code == 200
    _set_matrix(app, set(MEMBER_DEFAULT_PERMISSIONS) - {"centers"}, set())
    assert auth_client.get(f"/documents/{doc_id}").status_code == 403


def test_photo_needs_at_least_one_category(app: Flask, soutien_client: FlaskClient) -> None:
    doc_id = _make_document(app, DocumentType.PHOTO, "droits_photo.pdf")
    assert soutien_client.get(f"/documents/{doc_id}").status_code == 403
    _set_matrix(app, set(MEMBER_DEFAULT_PERMISSIONS), {"polls"})
    assert soutien_client.get(f"/documents/{doc_id}").status_code == 200


def test_uploader_opens_own_receipt(app: Flask, member_user: UserInfo) -> None:
    doc_id = _make_document(
        app, DocumentType.RECEIPT, "droits_justif.pdf", uploaded_by_id=member_user.id
    )
    assert _client(app, member_user.id).get(f"/documents/{doc_id}").status_code == 200


def test_gallery_hides_documents_the_member_cannot_open(
    app: Flask, auth_client: FlaskClient
) -> None:
    _make_document(app, DocumentType.INVOICE, "droits_facture_cachee.pdf")
    _make_document(app, DocumentType.PHOTO, "droits_photo_visible.pdf")
    body = auth_client.get("/documents/").get_data(as_text=True)
    assert "droits_photo_visible.pdf" in body
    assert "droits_facture_cachee.pdf" not in body
