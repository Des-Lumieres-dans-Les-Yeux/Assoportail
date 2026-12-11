"""Spec 2026-12-08 W6 §1 — verrouillage par couple (compte, IP) — audit K3.

L'ancien schéma verrouillait le COMPTE à 5 échecs venus de ≥2 adresses :
tout attaquant connaissant l'identifiant pouvait verrouiller le compte de la
victime (DoS). Le verrou opérationnel est désormais le couple (compte, IP) —
fenêtre glissante 10 min, seuil 5 — doublé d'un seau IP global (tous comptes
confondus, seuil ``_IP_BLOCK_ATTEMPTS``).
"""

from __future__ import annotations

import time

import redis as redis_lib
from flask import Flask
from flask.testing import FlaskClient

from app.blueprints.auth import routes as auth_routes
from app.models.user import UserRole
from tests.conftest import UserInfo, _create_user

GENERIC_REFUSAL = "Adresse email ou mot de passe incorrect"


def _login(client: FlaskClient, email: str, password: str, ip: str):
    return client.post(
        "/auth/login",
        data={"email": email, "password": password},
        environ_base={"REMOTE_ADDR": ip},
    )


def _redis(app: Flask):
    return redis_lib.from_url(app.config["RATELIMIT_STORAGE_URI"])


def _purge(app: Flask, *values: str) -> None:
    """Supprime les clés de verrouillage des emails/IP d'un test."""
    r = _redis(app)
    for value in values:
        for key in r.scan_iter(match=f"*{value}*"):
            r.delete(key)


class TestLockoutConstants:
    """Les constantes du schéma W6, montrées et documentées (D-W6-1/1b)."""

    def test_schema_constants(self) -> None:
        # Seuil couple : 5 échecs (donné par la spec W6).
        assert auth_routes._PAIR_MAX_ATTEMPTS == 5
        # Fenêtre GLISSANTE de 10 minutes (donné par la spec W6).
        assert auth_routes._LOCKOUT_WINDOW_SECONDS == 600
        # Seau IP global : 10 échecs, tous comptes confondus. Autonomie
        # documentée D-W6-1b — strictement supérieur au seuil couple (5) pour
        # que le verrouillage par couple ait un sens propre (marteler UN
        # compte depuis UNE IP le verrouille à 5 sans bloquer l'IP partagée
        # pour les autres comptes avant 10) ; assez bas pour rattraper une
        # répartition d'échecs sur plusieurs comptes depuis une même IP.
        assert auth_routes._IP_BLOCK_ATTEMPTS == 10


class TestPairLockoutNoCrossLock:
    """§1a/§1b — le compte lui-même n'est plus verrouillable."""

    def test_five_failures_from_ip1_lock_the_pair_not_the_account(
        self, app: Flask, member_user: UserInfo
    ) -> None:
        """§1a : 5 échecs depuis IP1 sur userA → 6e refusé depuis IP1, MAIS
        connexion réussie de userA depuis IP2 acceptée immédiatement."""
        ip1, ip2 = "203.0.113.141", "203.0.113.142"
        _purge(app, member_user.email, ip1, ip2)

        c = app.test_client()
        for _ in range(5):
            refused = _login(c, member_user.email, "mauvais", ip1)
            assert refused.status_code == 200
            assert GENERIC_REFUSAL in refused.data.decode()

        # 6e essai depuis IP1, même avec le BON mot de passe : couple verrouillé.
        sixth = _login(c, member_user.email, "motdepasse123", ip1)
        assert sixth.status_code == 200
        assert GENERIC_REFUSAL in sixth.data.decode()

        # Pas de verrou transversal : depuis IP2, la connexion aboutit.
        c2 = app.test_client()
        ok = _login(c2, member_user.email, "motdepasse123", ip2)
        assert ok.status_code in {301, 302}

    def test_attacker_many_ips_never_locks_the_account(
        self, app: Flask, member_user: UserInfo
    ) -> None:
        """§1b : un attaquant ne verrouille PAS le compte depuis autant d'IP
        qu'il veut — chaque IP ne verrouille que son propre couple."""
        ip1, ip2, ip3 = "203.0.113.143", "203.0.113.144", "203.0.113.145"
        _purge(app, member_user.email, ip1, ip2, ip3)

        for ip in (ip1, ip2):
            c = app.test_client()
            for _ in range(5):
                _login(c, member_user.email, "mauvais", ip)

        # Le compte reste connectable depuis une IP vierge.
        victim = app.test_client()
        ok = _login(victim, member_user.email, "motdepasse123", ip3)
        assert ok.status_code in {301, 302}

    def test_success_resets_the_pair_from_zero(self, app: Flask, member_user: UserInfo) -> None:
        """§1b : après succès depuis IP2, un nouvel essai mauvais depuis IP2
        repart de 0 — 3 échecs après le succès ne verrouillent pas le couple.

        (Le reverrouillage à 5 échecs frais est couvert par §1a ; le tester ici
        ferait monter le seau IP de la même adresse au-delà de son seuil et
        confondrait les deux signaux.)"""
        ip2 = "203.0.113.146"
        _purge(app, member_user.email, ip2)

        c = app.test_client()
        for _ in range(2):
            _login(c, member_user.email, "mauvais", ip2)
        ok = _login(c, member_user.email, "motdepasse123", ip2)
        assert ok.status_code in {301, 302}

        # Client frais : 3 nouveaux échecs — sans remise à zéro par le succès,
        # ils s'ajouteraient aux 2 précédents (5 ≥ seuil du couple) et
        # verrouilleraient IP2 pour ce compte ; avec la remise à zéro, le
        # couple repart de 0.
        c2 = app.test_client()
        for _ in range(3):
            _login(c2, member_user.email, "mauvais", ip2)
        ok2 = _login(c2, member_user.email, "motdepasse123", ip2)
        assert ok2.status_code in {301, 302}


class TestIpBucket:
    """§1c — seau IP global : la répartition sur plusieurs comptes ne protège pas."""

    def test_ip_bucket_locks_after_threshold(
        self, app: Flask, member_user: UserInfo, bureau_user: UserInfo
    ) -> None:
        """5 échecs depuis IP1 sur le compte A + 5 sur le compte B : IP1 finit
        verrouillée (seau IP) au-delà du second seuil global IP. Un compte
        JAMAIS visé est refusé depuis IP1 et accepté depuis IP2."""
        ip1, ip2 = "203.0.113.148", "203.0.113.150"
        tiers = _create_user(app, "tiers-seau@test.com", "Tierce", "Personne", UserRole.MEMBER)
        _purge(app, member_user.email, bureau_user.email, tiers.email, ip1, ip2)

        c = app.test_client()
        for _ in range(5):
            _login(c, member_user.email, "mauvais", ip1)
        for _ in range(5):
            _login(c, bureau_user.email, "mauvais", ip1)

        # Le seuil global IP est atteint : montre la constante (D-W6-1b).
        assert auth_routes._IP_BLOCK_ATTEMPTS == 10
        assert auth_routes._is_ip_blocked(ip1) is True

        # Compte JAMAIS visé : refusé depuis IP1 (seau IP), accepté depuis IP2.
        refused = _login(c, tiers.email, "motdepasse123", ip1)
        assert refused.status_code == 200
        assert GENERIC_REFUSAL in refused.data.decode()

        c2 = app.test_client()
        ok = _login(c2, tiers.email, "motdepasse123", ip2)
        assert ok.status_code in {301, 302}


class TestPairIsolation:
    """§1d — un succès ne débloque que SON couple."""

    def test_success_one_account_does_not_unlock_another(
        self, app: Flask, member_user: UserInfo, bureau_user: UserInfo
    ) -> None:
        """5 échecs depuis IP1 sur B verrouillent (B, IP1) ; le succès de A
        depuis IP1 laisse le couple (B, IP1) intact."""
        ip1 = "203.0.113.147"
        _purge(app, member_user.email, bureau_user.email, ip1)

        c = app.test_client()
        for _ in range(5):
            _login(c, bureau_user.email, "mauvais", ip1)

        # A se connecte depuis IP1 (son couple est vierge ; le seau IP est à
        # 5 < 10 — IP1 n'est pas bloquée).
        c2 = app.test_client()
        ok = _login(c2, member_user.email, "motdepasse123", ip1)
        assert ok.status_code in {301, 302}

        # B reste verrouillé depuis IP1 : le succès de A n'a pas effacé
        # le couple de B.
        c3 = app.test_client()
        refused = _login(c3, bureau_user.email, "motdepasse123", ip1)
        assert refused.status_code == 200
        assert GENERIC_REFUSAL in refused.data.decode()


class TestSlidingWindow:
    """La fenêtre est glissante : les échecs plus vieux que 10 min sortent du compte."""

    def test_old_failures_age_out_of_the_window(self, app: Flask, member_user: UserInfo) -> None:
        ip1 = "203.0.113.149"
        _purge(app, member_user.email, ip1)
        r = _redis(app)
        key = f"lockout:pair:{member_user.email}:{ip1}"
        stale = time.time() - auth_routes._LOCKOUT_WINDOW_SECONDS - 60
        # 5 échecs « anciens » (hors fenêtre) posés directement dans le ZSET —
        # seule façon de tester une fenêtre de 10 minutes sans attendre.
        r.zadd(key, {f"old-{i}": stale for i in range(5)})
        r.expire(key, auth_routes._LOCKOUT_WINDOW_SECONDS)

        assert auth_routes._is_pair_locked_out(member_user.email, ip1) is False

        for _ in range(5):
            auth_routes._record_failed_attempt(member_user.email, ip1)
        assert auth_routes._is_pair_locked_out(member_user.email, ip1) is True
