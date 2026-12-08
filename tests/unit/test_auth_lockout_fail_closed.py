"""Verrouillage fail-closed : Redis en panne, connexion et réinitialisation refusées.

Quand l'état du verrouillage (compte verrouillé ou adresse bloquée) ne peut
pas être lu, la tentative est refusée avec un message d'indisponibilité
identique pour tous les comptes, l'erreur est journalisée, et rien n'est
écrit : compteurs intacts au retour de Redis, ligne utilisateur inchangée.
"""

from __future__ import annotations

import hashlib
import html
import logging

import pytest
import redis as redis_lib
from flask import Flask
from flask.testing import FlaskClient

from app.blueprints.auth import routes as auth_routes
from app.extensions import db as _db
from app.models.user import User
from tests.conftest import UserInfo

UNAVAILABLE = "Service temporairement indisponible"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _login(client: FlaskClient, email: str, password: str, ip: str | None = None):
    kwargs = {"environ_base": {"REMOTE_ADDR": ip}} if ip else {}
    return client.post("/auth/login", data={"email": email, "password": password}, **kwargs)


def _kill_redis(monkeypatch) -> None:
    """Panne Redis simulée : tout appel à _get_redis lève une ConnectionError."""

    def boom():
        raise redis_lib.ConnectionError("Connection refused")

    monkeypatch.setattr(auth_routes, "_get_redis", boom)


@pytest.fixture
def redis_down(monkeypatch) -> None:
    """Simule une panne Redis pour la durée du test."""
    _kill_redis(monkeypatch)


def _redis(app: Flask):
    return redis_lib.from_url(app.config["RATELIMIT_STORAGE_URI"])


def _purge(r, *values: str) -> None:
    """Supprime les clés de verrouillage des emails/IP d'un test."""
    for value in values:
        for key in r.scan_iter(match=f"*{value}*"):
            r.delete(key)


def _user_row(app: Flask, email: str) -> dict:
    """Instantané de la ligne utilisateur (détection de toute écriture DB)."""
    with app.app_context():
        user = _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one()
        snapshot = {
            "password_hash": user.password_hash,
            "is_active": user.is_active,
            "session_version": user.session_version,
            "must_change_password": user.must_change_password,
        }
        _db.session.remove()
    return snapshot


# ---------------------------------------------------------------------------
# Connexion : refus explicite, identique quel que soit le compte, journalisé
# ---------------------------------------------------------------------------


class TestLoginRefusedWhenRedisDown:
    """Panne Redis → la connexion est refusée avec un message d'indisponibilité."""

    def test_correct_password_refused_when_redis_down(
        self, app: Flask, member_user: UserInfo, redis_down
    ) -> None:
        c = app.test_client()
        resp = _login(c, member_user.email, "motdepasse123", ip="203.0.113.71")
        assert resp.status_code == 503
        assert UNAVAILABLE in html.unescape(resp.data.decode())
        # Aucune session ouverte : la page protégée renvoie vers la connexion.
        assert c.get("/members/profile").status_code in {301, 302}

    def test_refusal_is_identical_for_known_and_unknown_accounts(
        self, app: Flask, member_user: UserInfo, redis_down
    ) -> None:
        known = _login(app.test_client(), member_user.email, "motdepasse123", ip="203.0.113.72")
        unknown = _login(app.test_client(), "personne@test.com", "x", ip="203.0.113.72")
        assert known.status_code == unknown.status_code == 503
        assert known.data.replace(member_user.email.encode(), b"") == unknown.data.replace(
            b"personne@test.com", b""
        )

    def test_outage_is_logged_as_an_error(
        self, app: Flask, member_user: UserInfo, redis_down, caplog
    ) -> None:
        with caplog.at_level(logging.ERROR):
            _login(app.test_client(), member_user.email, "motdepasse123", ip="203.0.113.73")
        assert any(
            r.levelno == logging.ERROR and "Redis indisponible" in r.getMessage()
            for r in caplog.records
        )


# ---------------------------------------------------------------------------
# Retour de Redis : compteurs intacts, pas de verrou fantôme DB
# ---------------------------------------------------------------------------


class TestCountersIntactAcrossOutage:
    """La panne ne touche ni les compteurs Redis, ni la ligne utilisateur."""

    def test_outage_leaves_counters_and_db_untouched(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        email = member_user.email
        ip_a = "203.0.113.81"
        ip_b = "203.0.113.82"
        r = _redis(app)
        _purge(r, email, ip_a, ip_b)

        # Un échec réel avant la panne (compteur = 1, une adresse).
        auth_routes._record_failed_attempt(email, ip_a)
        assert r.hgetall(f"login_fail_pair:{email}") == {ip_a.encode(): b"1"}
        row_before = _user_row(app, email)

        # Panne : le bon mot de passe est refusé, sans erreur serveur.
        _kill_redis(monkeypatch)
        c = app.test_client()
        resp = _login(c, email, "motdepasse123", ip=ip_b)
        assert resp.status_code == 503
        assert UNAVAILABLE in html.unescape(resp.data.decode())

        # Redis revient.
        monkeypatch.undo()

        # Compteurs intacts : ni incrémentés (le refus précède l'enregistrement),
        # ni effacés.
        assert r.hgetall(f"login_fail_pair:{email}") == {ip_a.encode(): b"1"}

        # Pas de verrou fantôme : la ligne utilisateur est intacte.
        assert _user_row(app, email) == row_before

        # Connexion légitime possible après retour (1 échec < 5 → pas verrouillé).
        c2 = app.test_client()
        assert _login(c2, email, "motdepasse123", ip=ip_b).status_code in {301, 302}


# ---------------------------------------------------------------------------
# Le chemin réinitialisation applique le même refus
# ---------------------------------------------------------------------------


class TestResetPathFailClosed:
    """Adresse non vérifiable pendant la panne → refus, rien ne change."""

    def test_reset_password_refused_when_redis_down(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email=member_user.email)
            ).scalar_one()
            token = auth_routes._generate_reset_token(user.id)
            user.reset_token_hash = hashlib.sha256(token.encode()).hexdigest()
            _db.session.commit()
            _db.session.remove()

        _kill_redis(monkeypatch)
        c = app.test_client()
        resp = c.post(
            f"/auth/reset-password/{token}",
            data={"new_password": "nouveau-mdp-123", "new_password_confirm": "nouveau-mdp-123"},
            environ_base={"REMOTE_ADDR": "203.0.113.85"},
        )
        assert resp.status_code == 503
        assert UNAVAILABLE in html.unescape(resp.data.decode())

        # Le mot de passe n'a PAS été changé : l'ancien fonctionne au retour.
        monkeypatch.undo()
        c2 = app.test_client()
        assert _login(c2, member_user.email, "motdepasse123", ip="203.0.113.86").status_code in {
            301,
            302,
        }
