"""Unit tests — formulaires membre : rôle et droits.

Contrat : specs/2026-12-10-rbac-soutiens.md (libellés des rôles, bureau qui
corrige le rôle d'un compte en attente) et décision utilisateur 2026-12-14
« rôle seul » : les droits viennent du rôle (page « Droits par rôle ») ; le
formulaire membre n'a plus de cases de permissions, une éventuelle liste
soumise est ignorée.

Données 100 % fictives ; CSRF désactivé en config de test (pattern
``test_members.py``) ; aucun appel réseau.
"""

from __future__ import annotations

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
        _db.session.add(user)
        _db.session.commit()
        return user.id


def _effective(app: Flask, *, email: str | None = None, uid: int | None = None):
    with app.app_context():
        if uid is not None:
            user = _db.session.get(User, uid)
        else:
            user = _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one_or_none()
        assert user is not None
        return user.role, set(user.effective_permissions), user.is_active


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


class TestRoleDecidesRights:
    """Les droits suivent le rôle ; une liste soumise est ignorée."""

    def test_create_soutien_ignores_submitted_permissions(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        response = bureau_client.post(
            "/members/new",
            data={**_FORM_BASE, "role": "soutien", "permissions": _ALL_PERMISSIONS},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        role, perms, _ = _effective(app, email="nadia.cherif@test.example")
        assert role == UserRole.SOUTIEN
        assert perms == set()

    def test_create_member_gets_member_role_rights(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        bureau_client.post(
            "/members/new",
            data={**_FORM_BASE, "role": "member", "permissions": ["events"]},
            follow_redirects=False,
        )
        role, perms, _ = _effective(app, email="nadia.cherif@test.example")
        assert role == UserRole.MEMBER
        assert perms == set(MEMBER_DEFAULT_PERMISSIONS)

    def test_member_becoming_soutien_loses_member_rights(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        uid = _make_user(app, "ancien@test.example", UserRole.MEMBER)
        bureau_client.post(
            f"/members/{uid}/edit",
            data={
                **_FORM_BASE,
                "email": "ancien@test.example",
                "role": "soutien",
                "is_active": "y",
            },
            follow_redirects=False,
        )
        role, perms, _ = _effective(app, uid=uid)
        assert role == UserRole.SOUTIEN
        assert perms == set()


class TestBureauCanCorrectRoleAndActivate:
    """Le bureau change le rôle d'un compte en attente et l'active."""

    def test_activate_pending_account_by_assigning_role(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Compte en attente (synchro) → rôle corrigé + activation via le
        formulaire d'édition existant (flux « notification → assignation »)."""
        uid = _make_user(app, "en.attente@test.example", UserRole.SOUTIEN, is_active=False)
        response = bureau_client.post(
            f"/members/{uid}/edit",
            data={
                **_FORM_BASE,
                "email": "en.attente@test.example",
                "role": "member",
                "is_active": "y",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        role, perms, is_active = _effective(app, uid=uid)
        assert is_active is True
        assert role == UserRole.MEMBER
        assert perms == set(MEMBER_DEFAULT_PERMISSIONS)


class TestFormTemplate:
    """Le formulaire renvoie à la page « Droits par rôle », sans cases."""

    def test_create_form_points_to_role_rights(self, bureau_client: FlaskClient) -> None:
        body = bureau_client.get("/members/new").data.decode()
        assert 'name="permissions"' not in body
        assert "/members/droits" in body

    def test_edit_form_points_to_role_rights(self, app: Flask, bureau_client: FlaskClient) -> None:
        for role in (UserRole.SOUTIEN, UserRole.MEMBER):
            uid = _make_user(app, f"{role.value}.form@test.example", role)
            body = bureau_client.get(f"/members/{uid}/edit").data.decode()
            assert 'name="permissions"' not in body
            assert "/members/droits" in body
