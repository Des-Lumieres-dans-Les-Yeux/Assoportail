"""Garde globale du rôle « Membre soutien » et accès aux documents par type.

Contrat : specs/2026-12-10-rbac-soutiens.md, arbitrage 2a — le soutien
n'accède qu'au tableau de bord et à son propre profil. Toute page réservée
aux comptes connectés lui est refusée, y compris les pages protégées par
``login_required`` seul (documents, centres, réunions, événements…), et
celles qui seront ajoutées plus tard (liste fermée par défaut).

Documents : factures, justificatifs et reçus fiscaux exigent le droit
trésorerie, les conventions le droit centres ; le déposant voit ce qu'il a
déposé. Données 100 % fictives ; aucun appel réseau.
"""

from __future__ import annotations

import os
import re

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import _SOUTIEN_ALLOWED_ENDPOINTS
from app.decorators import bureau_required, view_requires_login
from app.extensions import db as _db
from app.extensions import limiter
from app.models.document import Document, DocumentType
from app.models.user import User, UserRole
from tests.conftest import UserInfo


def _make_user(app: Flask, email: str, role: UserRole, permissions: list[str] | None = None) -> int:
    with app.app_context():
        user = User(
            email=email,
            first_name="Compte",
            last_name="Test",
            role=role,
            is_active=True,
            must_change_password=False,
            permissions=permissions or [],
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


def _url_for_rule(rule) -> str:
    """URL concrète d'une règle : chaque variable reçoit une valeur factice."""

    def repl(match: re.Match) -> str:
        converter = match.group(1) or ""
        return "1" if converter.startswith("int") else "x"

    return re.sub(r"<(?:(\w+)(?:\([^)]*\))?:)?\w+>", repl, rule.rule)


# ---------------------------------------------------------------------------
# view_requires_login
# ---------------------------------------------------------------------------


def test_view_requires_login_detects_decorated_views(app: Flask) -> None:
    assert view_requires_login(app.view_functions["documents.gallery"])
    assert view_requires_login(app.view_functions["treasury.list_transactions"])
    assert view_requires_login(bureau_required(lambda: None))


def test_view_requires_login_false_for_public_views(app: Flask) -> None:
    assert not view_requires_login(app.view_functions["auth.login"])
    assert not view_requires_login(app.view_functions["centers.sign_document"])
    assert not view_requires_login(app.view_functions["events.volunteer_register"])
    assert not view_requires_login(None)


# ---------------------------------------------------------------------------
# Garde soutien
# ---------------------------------------------------------------------------


def test_soutien_refused_on_every_login_page_outside_allowlist(app: Flask) -> None:
    """Toutes les pages connectées hors liste blanche → 403, sans exception."""
    client = _client(app, _make_user(app, "soutien@test.com", UserRole.SOUTIEN))
    limiter.enabled = False
    checked = 0
    try:
        for rule in app.url_map.iter_rules():
            endpoint = rule.endpoint
            if endpoint in _SOUTIEN_ALLOWED_ENDPOINTS:
                continue
            if not view_requires_login(app.view_functions.get(endpoint)):
                continue
            method = "GET" if "GET" in rule.methods else sorted(rule.methods - {"OPTIONS"})[0]
            resp = client.open(_url_for_rule(rule), method=method)
            assert resp.status_code == 403, f"{method} {rule.rule} → {resp.status_code}"
            checked += 1
    finally:
        limiter.enabled = True
    assert checked > 100


@pytest.mark.parametrize(
    "path", ["/documents/", "/centers/", "/meetings/", "/events/", "/tasks/", "/polls/"]
)
def test_soutien_refused_on_former_login_only_pages(app: Flask, path: str) -> None:
    client = _client(app, _make_user(app, "soutien@test.com", UserRole.SOUTIEN))
    assert client.get(path).status_code == 403


@pytest.mark.parametrize("path", ["/", "/members/profile", "/members/profile/edit"])
def test_soutien_keeps_dashboard_and_profile(app: Flask, path: str) -> None:
    client = _client(app, _make_user(app, "soutien@test.com", UserRole.SOUTIEN))
    assert client.get(path).status_code == 200


def test_soutien_keeps_public_pages(app: Flask) -> None:
    """Connecté, le soutien garde les pages publiques (vitrine)."""
    client = _client(app, _make_user(app, "soutien@test.com", UserRole.SOUTIEN))
    assert client.get("/vitrine/").status_code == 200


def test_soutien_cannot_download_any_document(app: Flask) -> None:
    soutien_id = _make_user(app, "soutien@test.com", UserRole.SOUTIEN)
    doc_id = _make_document(app, DocumentType.PHOTO, "garde_photo.pdf", uploaded_by_id=soutien_id)
    assert _client(app, soutien_id).get(f"/documents/{doc_id}").status_code == 403


def test_member_access_unchanged(auth_client: FlaskClient) -> None:
    assert auth_client.get("/events/").status_code == 200
    assert auth_client.get("/documents/").status_code == 200


# ---------------------------------------------------------------------------
# Documents : accès par type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doc_type", [DocumentType.INVOICE, DocumentType.RECEIPT, DocumentType.CERFA]
)
def test_member_without_treasury_cannot_open_financial_documents(
    app: Flask, auth_client: FlaskClient, doc_type: DocumentType
) -> None:
    doc_id = _make_document(app, doc_type, f"garde_{doc_type.value}.pdf")
    assert auth_client.get(f"/documents/{doc_id}").status_code == 403


def test_member_with_treasury_opens_financial_documents(app: Flask) -> None:
    uid = _make_user(app, "tresorier@test.com", UserRole.MEMBER, ["treasury"])
    doc_id = _make_document(app, DocumentType.INVOICE, "garde_facture_t.pdf")
    assert _client(app, uid).get(f"/documents/{doc_id}").status_code == 200


def test_contract_requires_centers_permission(app: Flask) -> None:
    doc_id = _make_document(app, DocumentType.CONTRACT, "garde_convention.pdf")
    without = _make_user(app, "sans@test.com", UserRole.MEMBER)
    with_centers = _make_user(app, "avec@test.com", UserRole.MEMBER, ["centers"])
    assert _client(app, without).get(f"/documents/{doc_id}").status_code == 403
    assert _client(app, with_centers).get(f"/documents/{doc_id}").status_code == 200


def test_uploader_opens_own_receipt(app: Flask, member_user: UserInfo) -> None:
    doc_id = _make_document(
        app, DocumentType.RECEIPT, "garde_justif.pdf", uploaded_by_id=member_user.id
    )
    assert _client(app, member_user.id).get(f"/documents/{doc_id}").status_code == 200


def test_member_opens_photo(app: Flask, auth_client: FlaskClient) -> None:
    doc_id = _make_document(app, DocumentType.PHOTO, "garde_photo_m.pdf")
    assert auth_client.get(f"/documents/{doc_id}").status_code == 200


def test_bureau_opens_everything(app: Flask, bureau_client: FlaskClient) -> None:
    for doc_type in (DocumentType.INVOICE, DocumentType.CERFA, DocumentType.CONTRACT):
        doc_id = _make_document(app, doc_type, f"garde_b_{doc_type.value}.pdf")
        assert bureau_client.get(f"/documents/{doc_id}").status_code == 200


def test_gallery_hides_documents_the_member_cannot_open(
    app: Flask, auth_client: FlaskClient
) -> None:
    _make_document(app, DocumentType.INVOICE, "garde_facture_cachee.pdf")
    _make_document(app, DocumentType.PHOTO, "garde_photo_visible.pdf")
    body = auth_client.get("/documents/").get_data(as_text=True)
    assert "garde_photo_visible.pdf" in body
    assert "garde_facture_cachee.pdf" not in body
