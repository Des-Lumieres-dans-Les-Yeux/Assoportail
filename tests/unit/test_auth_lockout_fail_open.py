"""Spec 2026-12-08 W6 §2 — fail-open sur panne Redis (D-W6-2).

Un incident Redis ne doit plus couper le portail : la vérification du
verrouillage est sautée, un warning serveur est émis au plus 1 fois par
heure, et les compteurs repartent proprement au retour de Redis. Ce fichier
remplace ``test_auth_lockout_fail_closed.py`` (décision D2 de la spec
``2026-12-08-fail-closed-lockout-env-lock``, surclassée — voir «
Contradictions signalées » dans la spec W6).
"""

from __future__ import annotations

import hashlib
import logging

import pytest
import redis as redis_lib
from flask import Flask
from flask.testing import FlaskClient

from app.blueprints.auth import routes as auth_routes
from app.extensions import db as _db
from app.models.user import User
from tests.conftest import UserInfo

GENERIC_REFUSAL = "Adresse email ou mot de passe incorrect"


def _login(client: FlaskClient, email: str, password: str, ip: str | None = None):
    kwargs = {"environ_base": {"REMOTE_ADDR": ip}} if ip else {}
    return client.post("/auth/login", data={"email": email, "password": password}, **kwargs)


def _kill_redis(monkeypatch) -> None:
    """Panne Redis simulée : tout appel à _get_redis lève une ConnectionError."""

    def boom():
        raise redis_lib.ConnectionError("Connection refused")

    monkeypatch.setattr(auth_routes, "_get_redis", boom)


def _reset_warn_guard(monkeypatch) -> None:
    """Remet à zéro la garde « 1 warning/heure » (état de module).

    raising=False : l'attribut n'existe qu'après implémentation — en phase
    rouge, le test doit rougir pour la PROPRIÉTÉ, pas pour l'import.
    """
    monkeypatch.setattr(auth_routes, "_redis_down_warned_at", None, raising=False)


@pytest.fixture
def redis_down(monkeypatch):
    """Panne Redis pour la durée du test + garde-fou warning remis à zéro."""
    _reset_warn_guard(monkeypatch)
    _kill_redis(monkeypatch)


def _redis(app: Flask):
    return redis_lib.from_url(app.config["RATELIMIT_STORAGE_URI"])


def _purge(app: Flask, *values: str) -> None:
    r = _redis(app)
    for value in values:
        for key in r.scan_iter(match=f"*{value}*"):
            r.delete(key)


class TestLoginFailOpen:
    """Panne Redis → la connexion suit son cours normal (disponibilité d'abord)."""

    def test_valid_login_succeeds_when_redis_down(
        self, app: Flask, member_user: UserInfo, redis_down
    ) -> None:
        c = app.test_client()
        resp = _login(c, member_user.email, "motdepasse123", "203.0.113.161")
        assert resp.status_code in {301, 302}
        # Session réellement ouverte : la page protégée ne renvoie pas connexion.
        assert c.get("/members/profile").status_code not in {301, 302}

    def test_outage_warning_emitted_at_most_once_per_hour(
        self, app: Flask, member_user: UserInfo, redis_down, caplog
    ) -> None:
        """Plusieurs tentatives en panne → un seul warning serveur (1 fois/heure
        maximum, pas à chaque requête)."""
        with caplog.at_level(logging.WARNING):
            for i in range(3):
                c = app.test_client()
                _login(c, member_user.email, "motdepasse123", f"203.0.113.16{i}")
        outage_warnings = [r for r in caplog.records if "fail-open" in r.getMessage()]
        assert len(outage_warnings) == 1


class TestCountersRestartClean:
    """Au retour de Redis, les compteurs repartent proprement."""

    def test_counters_restart_clean_when_redis_returns(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        email = member_user.email
        ip1 = "203.0.113.171"
        _purge(app, email, ip1)
        _reset_warn_guard(monkeypatch)
        _kill_redis(monkeypatch)

        # Pendant la panne : 3 échecs — non enregistrés (Redis injoignable à
        # l'écriture), mais la connexion ne casse pas.
        c = app.test_client()
        for _ in range(3):
            _login(c, email, "mauvais", ip1)

        # Retour de Redis.
        monkeypatch.undo()

        # 4 échecs ne verrouillent PAS : les 3 échecs de la panne n'ont pas
        # fuité dans les compteurs (sinon 3 + 4 ≥ 5 → couple verrouillé).
        for _ in range(4):
            _login(c, email, "mauvais", ip1)
        ok = _login(c, email, "motdepasse123", ip1)
        assert ok.status_code in {301, 302}

        # Le verrouillage reprend son cours : 5 échecs frais → couple verrouillé.
        c2 = app.test_client()
        for _ in range(5):
            _login(c2, email, "mauvais", ip1)
        refused = _login(c2, email, "motdepasse123", ip1)
        assert refused.status_code == 200
        assert GENERIC_REFUSAL in refused.data.decode()


class TestResetPathFailOpen:
    """Le chemin réinitialisation passe aussi en fail-open (page neutre non
    déclenchée pendant la panne — le formulaire est traité normalement)."""

    def test_reset_password_succeeds_when_redis_down(
        self, app: Flask, member_user: UserInfo, redis_down
    ) -> None:
        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email=member_user.email)
            ).scalar_one()
            token = auth_routes._generate_reset_token(user.id)
            user.reset_token_hash = hashlib.sha256(token.encode()).hexdigest()
            _db.session.commit()
            _db.session.remove()

        c = app.test_client()
        resp = c.post(
            f"/auth/reset-password/{token}",
            data={"new_password": "nouveau-mdp-123", "new_password_confirm": "nouveau-mdp-123"},
            environ_base={"REMOTE_ADDR": "203.0.113.181"},
        )
        assert resp.status_code in {301, 302}
        assert "/auth/login" in resp.headers["Location"]

        # Le nouveau mot de passe fonctionne — encore pendant la panne.
        c2 = app.test_client()
        assert _login(c2, member_user.email, "nouveau-mdp-123", "203.0.113.182").status_code in {
            301,
            302,
        }
