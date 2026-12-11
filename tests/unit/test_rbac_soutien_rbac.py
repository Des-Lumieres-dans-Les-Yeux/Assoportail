"""Unit tests — RBAC effectif du rôle « Membre soutien » (spec §3 point 5).

Contrat : specs/2026-12-10-rbac-soutiens.md — périmètre 2a : le soutien
authentifié et ACTIF accède au tableau de bord + sa propre adhésion
(profile) ; tout le reste est refusé :

  - 200 sur ``/`` (dashboard, ``@login_required``) ;
  - 200 sur ``/members/profile`` (``@login_required``) ;
  - 403 sur une route ``permission_required`` (``/social/`` — SOCIAL, et
    permissions vides → refus automatique) ;
  - 403 sur les routes bureau (``/members/``, ``/treasury/`` —
    ``bureau_required``) ;
  - bureau inchangé (200 partout où il allait avant).

Aucun décorateur n'est ajouté ni modifié : le refus vient de
``SOUTIEN_DEFAULT_PERMISSIONS`` vide + ``bureau_required`` existants.
Données 100 % fictives ; aucun appel réseau.
"""

from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.user import User, UserRole


def _make_user(app: Flask, email: str, role: UserRole, *, is_active: bool = True) -> int:
    with app.app_context():
        user = User(
            email=email,
            first_name="Soutien" if role == UserRole.SOUTIEN else "Compte",
            last_name="Test",
            role=role,
            is_active=is_active,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        _db.session.add(user)
        _db.session.commit()
        return user.id


def _auth_client(app: Flask, user_id: int) -> FlaskClient:
    """Client de test pré-connecté (pattern ``conftest.auth_client``)."""
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return c


@pytest.fixture
def soutien_client(app: Flask) -> FlaskClient:
    """Soutien actif — permissions vides (SOUTIEN_DEFAULT_PERMISSIONS)."""
    uid = _make_user(app, "soutien.rbac@test.example", UserRole.SOUTIEN)
    return _auth_client(app, uid)


class TestSoutienAccess:
    """Périmètre 2a : dashboard + adhésion propre, refus du reste."""

    def test_dashboard_ok(self, soutien_client: FlaskClient) -> None:
        assert soutien_client.get("/").status_code == 200

    def test_own_profile_ok(self, soutien_client: FlaskClient) -> None:
        assert soutien_client.get("/members/profile").status_code == 200

    def test_permission_required_route_refused(self, soutien_client: FlaskClient) -> None:
        """/social/ exige la permission SOCIAL — le soutien ne l'a pas."""
        assert soutien_client.get("/social/").status_code == 403

    @pytest.mark.parametrize("path", ["/members/", "/treasury/", "/members/soutiens"])
    def test_bureau_routes_refused(self, soutien_client: FlaskClient, path: str) -> None:
        """Routes ``bureau_required`` → 403 (non-bureau)."""
        assert soutien_client.get(path).status_code == 403


class TestBureauUnchanged:
    """Non-régression : le bureau garde tous ses accès."""

    def test_bureau_dashboard_ok(self, bureau_client: FlaskClient) -> None:
        assert bureau_client.get("/").status_code == 200

    def test_bureau_social_ok(self, bureau_client: FlaskClient) -> None:
        assert bureau_client.get("/social/").status_code == 200

    def test_bureau_members_ok(self, bureau_client: FlaskClient) -> None:
        assert bureau_client.get("/members/").status_code == 200

    def test_bureau_treasury_ok(self, bureau_client: FlaskClient) -> None:
        assert bureau_client.get("/treasury/").status_code == 200
