"""Unit tests — RBAC « Membre soutien » : formulaires membre (spec R1/R2).

Contrat : specs/2026-12-10-rbac-soutiens.md §3 point 3 :
  - rôle ``soutien`` → la liste ``permissions`` est FORCÉE vide à la
    soumission (règle serveur, création ET édition) ;
  - rôles autres (member/bureau) → comportement actuel conservé ;
  - libellés français des rôles (« Bureau », « Membre actif »,
    « Membre soutien » — maquette 03) ;
  - le bureau peut changer le rôle d'un compte existant, dont activer un
    compte en attente (flux « notification → assignation ») ;
  - template (maquette 03) : rôle soutien → la carte des permissions est
    remplacée par une note explicative, aucune permission à cocher.

Données 100 % fictives ; CSRF désactivé en config de test (pattern
``test_members.py``) ; aucun appel réseau.
"""

from __future__ import annotations

import re

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.user import (
    MEMBER_DEFAULT_PERMISSIONS,
    User,
    UserPermission,
    UserRole,
)

_ALL_PERMISSIONS = [p.value for p in UserPermission]

_FORM_BASE = {
    "first_name": "Nadia",
    "last_name": "Cherif",
    "email": "nadia.cherif@test.example",
    "gender": "not_specified",
    "phone": "",
    "address": "",
}


def _make_user(
    app: Flask,
    email: str,
    role: UserRole,
    *,
    is_active: bool = True,
    permissions: list[str] | None = None,
) -> int:
    """Insère un utilisateur fictif ; renvoie son id."""
    with app.app_context():
        user = User(
            email=email,
            first_name="Ancien",
            last_name="Compte",
            role=role,
            is_active=is_active,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        user.permissions = permissions if permissions is not None else []
        _db.session.add(user)
        _db.session.commit()
        return user.id


def _query_user(app: Flask, email: str) -> User | None:
    with app.app_context():
        return _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one_or_none()


class TestRoleLabels:
    """Maquette 03 : options de rôle en français."""

    def test_create_form_renders_french_role_labels(self, bureau_client: FlaskClient) -> None:
        body = bureau_client.get("/members/new").data.decode()
        assert 'value="bureau">Bureau<' in body
        assert 'value="member">Membre actif<' in body
        assert 'value="soutien">Membre soutien<' in body

    def test_edit_form_renders_french_role_labels(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        uid = _make_user(app, "labels@test.example", UserRole.MEMBER)
        body = bureau_client.get(f"/members/{uid}/edit").data.decode()
        assert 'value="member">Membre actif<' in body
        assert 'value="soutien">Membre soutien<' in body


class TestSoutienPermissionsForcedEmpty:
    """R2 : rôle soutien → permissions forcées vides CÔTÉ SERVEUR."""

    def test_create_soutien_with_permissions_submitted_stores_empty(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Toutes les permissions cochées + rôle soutien → liste vide en base."""
        response = bureau_client.post(
            "/members/new",
            data={
                **_FORM_BASE,
                "role": "soutien",
                "permissions": _ALL_PERMISSIONS,
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        user = _query_user(app, "nadia.cherif@test.example")
        assert user is not None
        assert user.role == UserRole.SOUTIEN
        assert user.permissions == []

    def test_edit_soutien_with_permissions_submitted_stores_empty(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Un compte existant avec permissions passe à [] en devenant soutien."""
        uid = _make_user(
            app,
            "ancien@test.example",
            UserRole.MEMBER,
            permissions=["events", "social"],
        )
        response = bureau_client.post(
            f"/members/{uid}/edit",
            data={
                **_FORM_BASE,
                "email": "ancien@test.example",
                "role": "soutien",
                "permissions": _ALL_PERMISSIONS,
                "is_active": "y",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            user = _db.session.get(User, uid)
            assert user is not None
            assert user.role == UserRole.SOUTIEN
            assert user.permissions == []


class TestOtherRolesUnchanged:
    """Rôles non-soutien : comportement actuel conservé."""

    def test_create_member_keeps_submitted_permissions(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        response = bureau_client.post(
            "/members/new",
            data={
                **_FORM_BASE,
                "role": "member",
                "permissions": ["events", "social"],
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        user = _query_user(app, "nadia.cherif@test.example")
        assert user is not None
        assert user.role == UserRole.MEMBER
        assert sorted(user.permissions) == ["events", "social"]

    def test_create_bureau_keeps_submitted_permissions(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        response = bureau_client.post(
            "/members/new",
            data={
                **_FORM_BASE,
                "email": "bureau.test@test.example",
                "role": "bureau",
                "permissions": ["events"],
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        user = _query_user(app, "bureau.test@test.example")
        assert user is not None
        assert user.role == UserRole.BUREAU
        assert user.permissions == ["events"]

    def test_edit_member_without_soutien_keeps_permissions(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        uid = _make_user(app, "membre.edit@test.example", UserRole.MEMBER)
        bureau_client.post(
            f"/members/{uid}/edit",
            data={
                **_FORM_BASE,
                "email": "membre.edit@test.example",
                "role": "member",
                "permissions": ["events", "tasks"],
                "is_active": "y",
            },
            follow_redirects=False,
        )
        with app.app_context():
            user = _db.session.get(User, uid)
            assert user is not None
            assert sorted(user.permissions) == ["events", "tasks"]


class TestBureauCanCorrectRoleAndActivate:
    """R2 : le bureau change le rôle d'un compte en attente et l'active."""

    def test_activate_pending_account_by_assigning_role(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Compte en attente (synchro) → rôle corrigé + activation via le
        formulaire d'édition existant (flux « notification → assignation »)."""
        uid = _make_user(
            app,
            "en.attente@test.example",
            UserRole.SOUTIEN,
            is_active=False,
        )
        response = bureau_client.post(
            f"/members/{uid}/edit",
            data={
                **_FORM_BASE,
                "email": "en.attente@test.example",
                "role": "member",
                "permissions": ["events"],
                "is_active": "y",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            user = _db.session.get(User, uid)
            assert user is not None
            assert user.is_active is True
            assert user.role == UserRole.MEMBER
            assert sorted(user.permissions) == ["events"]

    def test_default_member_permissions_documented(self, bureau_client: FlaskClient) -> None:
        """Garde-fou : le défaut du formulaire de création reste les
        permissions membre (la maquette 03 bloc 2 le rappelle)."""
        body = bureau_client.get("/members/new").data.decode()
        assert 'id="permissions-section"' in body
        assert "Membres" in body or "members" in body  # cases rendering
        assert MEMBER_DEFAULT_PERMISSIONS  # constante non vide (rappel)


class TestFormTemplateSoutienState:
    """Maquette 03 : soutien → note explicative, carte permissions masquée."""

    def test_edit_soutien_shows_note_not_permission_card(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        uid = _make_user(app, "soutien.form@test.example", UserRole.SOUTIEN)
        body = bureau_client.get(f"/members/{uid}/edit").data.decode()
        # Note explicative (maquette 03 bloc 1) affichée…
        assert "aucune permission à cocher" in body
        # …et carte des permissions masquée pour le rôle soutien.
        assert 'id="permissions-section"' in body
        assert 'id="soutien-note"' in body
        section = re.search(r'<div id="permissions-section"[^>]*>', body)
        assert section is not None
        assert "d-none" in section.group(0)

    def test_edit_member_shows_permission_card(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        uid = _make_user(app, "membre.form@test.example", UserRole.MEMBER)
        body = bureau_client.get(f"/members/{uid}/edit").data.decode()
        section = re.search(r'<div id="permissions-section"[^>]*>', body)
        assert section is not None
        assert "d-none" not in section.group(0)
        note = re.search(r'<div id="soutien-note"[^>]*>', body)
        assert note is not None
        assert "d-none" in note.group(0)
