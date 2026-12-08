"""Spec 2026-12-05-auth-lot1 — activation par lien, verrouillage, sessions.

Couvert ici, section par section :
  §1 activation du compte par lien (MD-1)
  §2 verrouillage après échecs (MD-2)
  §3 invalidation des sessions et des jetons (MD-3)
  §4 liens construits sur l'adresse configurée (MD-4)
  §5 durée de session (MD-5)
  §6 changement de mot de passe imposé
  §7 Redis indisponible ne bloque pas la connexion
"""

from __future__ import annotations

import hashlib
import html
import io
import re
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.user import User, UserRole
from tests.conftest import UserInfo, run_as_worker

ACTIVATE_URL_RE = re.compile(r"/auth/activate/([A-Za-z0-9_\-]+)")
RESET_URL_RE = re.compile(r"\S*/auth/reset-password/[A-Za-z0-9_.\-]+")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def captured_emails(app: Flask, monkeypatch) -> list[tuple[str, str, str]]:
    """E-mails d'activation (to, subject, body), la tâche exécutée comme par le worker."""
    import app.tasks.notifications as notifications

    calls: list[tuple[str, str, str]] = []
    run_as_worker(
        app, monkeypatch, notifications.send_activation_email_task, lambda *m: calls.append(m)
    )
    return calls


def _capture_reset_urls(app: Flask, monkeypatch) -> list[str]:
    """Liens de réinitialisation envoyés par la tâche, exécutée comme par le worker."""
    import app.tasks.notifications as notifications

    urls: list[str] = []

    def record(to_email: str, subject: str, body: str) -> None:
        match = RESET_URL_RE.search(body)
        assert match is not None, "aucun lien de réinitialisation dans l'e-mail"
        urls.append(match.group(0))

    run_as_worker(app, monkeypatch, notifications.send_password_reset_task, record)
    return urls


def _user_snapshot(app: Flask, email: str) -> dict:
    """Instantané des champs utilisateur nécessaires aux assertions."""
    with app.app_context():
        user = _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one_or_none()
        if user is None:
            return {}
        snapshot = {
            "id": user.id,
            "password_hash": user.password_hash,
            "activation_token_hash": user.activation_token_hash,
            "activation_token_expires_at": user.activation_token_expires_at,
            "must_change_password": user.must_change_password,
        }
        _db.session.remove()
    return snapshot


def _activation_token_from_body(body: str) -> str:
    match = ACTIVATE_URL_RE.search(body)
    assert match is not None, "aucun lien d'activation dans l'e-mail"
    return match.group(1)


def _login(
    client: FlaskClient,
    email: str,
    password: str,
    follow_redirects: bool = False,
    ip: str | None = None,
):
    kwargs = {"environ_base": {"REMOTE_ADDR": ip}} if ip else {}
    return client.post(
        "/auth/login",
        data={"email": email, "password": password},
        follow_redirects=follow_redirects,
        **kwargs,
    )


def _purge_lockout(app: Flask, *values: str) -> None:
    """Supprime les clés de verrouillage des emails/IP d'un test (ré-exécution propre)."""
    import redis

    r = redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
    for value in values:
        for key in r.scan_iter(match=f"*{value}*"):
            r.delete(key)


# ---------------------------------------------------------------------------
# §1 — Activation du compte par lien (MD-1)
# ---------------------------------------------------------------------------


class TestActivationLink:
    """La création et la réinitialisation par le bureau envoient un lien, pas un mot de passe."""

    def test_create_user_emails_a_link_and_no_password(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        """Création d'un compte → un lien d'activation, aucun mot de passe, tâche sans jeton."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Nouveau",
                "last_name": "Compte",
                "email": "nouveau@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )

        assert len(captured_emails) == 1
        to_email, _subject, body = captured_emails[0]
        assert to_email == "nouveau@test.com"
        # La tâche reçoit un message déjà rédigé (destinataire, sujet, corps),
        # jamais un identifiant utilisateur ni un mot de passe.
        assert ACTIVATE_URL_RE.search(body) is not None
        # Aucun mot de passe en clair : recherche de TOUTE valeur de type mot
        # de passe dans le corps (revue 2026-12-06, troisième passage,
        # correction 3 — l'ancienne assertion ne rejetait qu'une casse exacte
        # et laissait passer « Votre mot de passe temporaire : Abc123… »).
        # Regex : étiquette « mot de passe »/« password », jusqu'à trois mots
        # modificateurs (« temporaire », « actuel »…), puis « : » ou « = » et
        # une valeur. La regex proposée au mot près par la revue
        # (`\s*[:=]`) ne captait PAS son propre exemple (« temporaire » entre
        # l'étiquette et les deux-points) — d'où `(\w+\s+){0,3}`. Le corps
        # légitime (« … mot de passe via le lien suivant (…) : … ») ne matche
        # pas : plus de trois mots avant le deux-points.
        # Le corps ne contient qu'un seul secret, le jeton du lien (voir test
        # dédié « jeton uniquement dans le lien »).
        assert (
            re.search(r"(password|mot de passe)\s*(\w+\s+){0,3}[:=]\s*\S+", body, re.IGNORECASE)
            is None
        )

    def test_activation_token_hash_stored_not_plaintext(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        """Seul l'empreinte SHA-256 du jeton est enregistrée ; le clair nulle part."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Hash",
                "last_name": "Test",
                "email": "hash@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )

        token = _activation_token_from_body(captured_emails[0][2])
        snapshot = _user_snapshot(app, "hash@test.com")
        assert snapshot["activation_token_hash"] == hashlib.sha256(token.encode()).hexdigest()
        assert snapshot["activation_token_hash"] != token
        expires_at = snapshot["activation_token_expires_at"]
        assert expires_at is not None
        assert datetime.now(UTC) < expires_at <= datetime.now(UTC) + timedelta(hours=24, minutes=1)

    def test_login_refused_until_password_chosen(
        self, app: Flask, bureau_client: FlaskClient, captured_emails, client: FlaskClient
    ) -> None:
        """Tant que le mot de passe n'est pas choisi, la connexion est refusée."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Pas",
                "last_name": " Encore",
                "email": "pasencore@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        # Aucune valeur de mot de passe n'est utilisable avant activation.
        for password in ("motdepasse123", token, "N'importe quoi123"):
            response = _login(client, "pasencore@test.com", password)
            assert response.status_code == 200
            assert "Adresse email ou mot de passe incorrect" in response.data.decode()

        # Le lien choisit le mot de passe, puis la connexion fonctionne.
        chosen = "choix-perso-456"
        activate = client.get(f"/auth/activate/{token}", follow_redirects=False)
        assert activate.status_code == 200
        posted = client.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}
        assert "/auth/login" not in posted.headers["Location"]

        # Client frais (« client » est connecté après l'activation) : la
        # connexion aboutit sur le tableau de bord.
        fresh = app.test_client()
        response = _login(fresh, "pasencore@test.com", chosen, follow_redirects=True)
        assert response.status_code == 200

    def test_activation_link_sets_password_and_logs_in(
        self, app: Flask, bureau_client: FlaskClient, captured_emails, client: FlaskClient
    ) -> None:
        """Après choix du mot de passe : jeton invalidé, flag levé, personne connectée."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Actif",
                "last_name": "Test",
                "email": "actif@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        page = client.get(f"/auth/activate/{token}")
        assert page.status_code == 200

        chosen = "motdepasse-choisi-789"
        posted = client.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}

        # La personne est connectée : le dashboard répond.
        assert client.get("/").status_code == 200

        snapshot = _user_snapshot(app, "actif@test.com")
        assert snapshot["activation_token_hash"] is None
        assert snapshot["activation_token_expires_at"] is None
        assert snapshot["must_change_password"] is False
        assert snapshot["password_hash"] != chosen

    def test_activation_token_is_single_use(
        self, app: Flask, bureau_client: FlaskClient, captured_emails, client: FlaskClient
    ) -> None:
        """Un jeton réutilisé est refusé ; le lien n'est plus valable."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Unique",
                "last_name": "Test",
                "email": "unique@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        chosen = "premier-choix-123"
        first = client.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert first.status_code in {301, 302}

        # Réutilisation : le jeton est déjà invalidé — la page indique que le
        # lien n'est plus valable (même refus qu'un jeton inconnu).
        reused_get = client.get(f"/auth/activate/{token}")
        assert reused_get.status_code == 200
        assert "n'est plus valable" in reused_get.data.decode()

        reused_post = client.post(
            f"/auth/activate/{token}",
            data={"new_password": "second-choice-456", "new_password_confirm": "second-choice-456"},
        )
        assert reused_post.status_code == 200
        assert "n'est plus valable" in reused_post.data.decode()

        # Le mot de passe choisi la première fois reste celui qui marche ;
        # le second n'est jamais accepté. Client frais : « client » est déjà
        # connecté après l'activation.
        fresh = app.test_client()
        refused = _login(fresh, "unique@test.com", "second-choice-456")
        assert refused.status_code == 200
        assert "incorrect" in refused.data.decode()
        assert _login(fresh, "unique@test.com", chosen).status_code in {301, 302}

    def test_expired_activation_token_refused(
        self, app: Flask, bureau_client: FlaskClient, captured_emails, client: FlaskClient
    ) -> None:
        """Un jeton expiré (> 24 h) est refusé, sans information sur le compte."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Expire",
                "last_name": "Test",
                "email": "expire@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email="expire@test.com")
            ).scalar_one()
            user.activation_token_expires_at = datetime.now(UTC) - timedelta(hours=1)
            _db.session.commit()

        response = client.get(f"/auth/activate/{token}")
        assert response.status_code == 200
        assert "n'est plus valable" in response.data.decode()

    def test_unknown_activation_token_refused_same_message(self, client: FlaskClient) -> None:
        """Un jeton inconnu reçoit exactement le même refus (pas d'énumération)."""
        response = client.get("/auth/activate/jeton-inexistant-abc123", follow_redirects=True)
        assert response.status_code == 200
        assert "n'est plus valable" in response.data.decode()
        # Aucune information ne précise si le compte existe.
        assert "existe" not in response.data.decode()

    def test_email_contains_token_only_inside_link(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        """L'e-mail ne contient pas le jeton en dehors du lien."""
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Token",
                "last_name": "Seul",
                "email": "token-seul@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )

        to_email, _subject, body = captured_emails[0]
        token = _activation_token_from_body(body)
        assert body.count(token) == 1

    def test_admin_reset_emails_a_link_and_kills_old_password(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        member_user: UserInfo,
        captured_emails,
        client: FlaskClient,
    ) -> None:
        """Réinitialisation par le bureau : lien d'activation, ancien mot de passe inutilisable."""
        response = bureau_client.post(
            f"/auth/reset-password-admin/{member_user.id}", follow_redirects=False
        )
        assert response.status_code in {301, 302}

        assert len(captured_emails) == 1
        to_email, _subject, body = captured_emails[0]
        assert to_email == member_user.email
        token = _activation_token_from_body(body)

        # L'ancien mot de passe temporaire n'est plus envoyé et n'est plus utilisable.
        old = _login(client, member_user.email, "motdepasse123")
        assert old.status_code == 200
        assert "incorrect" in old.data.decode()

        # Le lien permet de choisir un mot de passe ; la connexion fonctionne ensuite.
        chosen = "nouveau-apres-reset-1"
        posted = client.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}

        snapshot = _user_snapshot(app, member_user.email)
        assert snapshot["must_change_password"] is False
        # Client frais (« client » est connecté après l'activation).
        fresh = app.test_client()
        assert _login(fresh, member_user.email, chosen).status_code in {301, 302}

    def test_members_new_creates_account_without_password(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        """Création via /members/new : même mécanisme d'activation, aucun mot de passe."""
        response = bureau_client.post(
            "/members/new",
            data={
                "first_name": "Membre",
                "last_name": "Nouveau",
                "email": "membre-nouveau@test.com",
                "role": "member",
                "gender": "not_specified",
                "phone": "",
                "address": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        assert len(captured_emails) == 1
        to_email, _subject, body = captured_emails[0]
        assert to_email == "membre-nouveau@test.com"
        assert ACTIVATE_URL_RE.search(body) is not None

        snapshot = _user_snapshot(app, "membre-nouveau@test.com")
        assert snapshot["activation_token_hash"] is not None
        assert snapshot["must_change_password"] is True


# ---------------------------------------------------------------------------
# §2 — Verrouillage après échecs (MD-2)
# ---------------------------------------------------------------------------


class TestLockout:
    """Échecs comptés par couple (compte, adresse réseau) et par adresse, sur 15 minutes."""

    def test_five_failures_lock_the_account_for_their_address_only(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """5 échecs depuis une adresse la verrouillent pour ce compte, pas les autres adresses."""
        ip_a = "203.0.113.11"
        ip_b = "203.0.113.12"
        _purge_lockout(app, member_user.email, ip_a, ip_b)

        for _ in range(5):
            refused = _login(client, member_user.email, "mauvais", ip=ip_a)
            assert refused.status_code == 200
            assert "incorrect" in refused.data.decode()

        # Le bon mot de passe est refusé depuis l'adresse fautive, avec le
        # message générique d'un mot de passe erroné : aucun signal distinct.
        locked = _login(client, member_user.email, "motdepasse123", ip=ip_a)
        assert locked.status_code == 200
        assert "Adresse email ou mot de passe incorrect" in locked.data.decode()
        assert "Trop de tentatives" not in locked.data.decode()

        ok = _login(client, member_user.email, "motdepasse123", ip=ip_b)
        assert ok.status_code in {301, 302}

    def test_failures_from_other_addresses_never_lock_the_owner(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """Des échecs répartis sur plusieurs adresses ne bloquent pas une adresse saine."""
        attackers = [f"203.0.113.{n}" for n in range(21, 31)]
        owner_ip = "203.0.113.99"
        _purge_lockout(app, member_user.email, owner_ip, *attackers)

        for ip in attackers:
            for _ in range(5):
                _login(client, member_user.email, "mauvais", ip=ip)

        ok = _login(client, member_user.email, "motdepasse123", ip=owner_ip)
        assert ok.status_code in {301, 302}

    def test_ipv6_failures_are_counted_per_slash_64(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """Changer d'adresse à l'intérieur de son /64 ne remet pas le compteur à zéro."""
        _purge_lockout(app, member_user.email, "2001:db8:1:2::", "2001:db8:1:3::")

        for n in range(1, 6):
            _login(client, member_user.email, "mauvais", ip=f"2001:db8:1:2::{n}")

        same_64 = _login(client, member_user.email, "motdepasse123", ip="2001:db8:1:2::99")
        assert same_64.status_code == 200
        assert "Adresse email ou mot de passe incorrect" in same_64.data.decode()

        other_64 = _login(client, member_user.email, "motdepasse123", ip="2001:db8:1:3::1")
        assert other_64.status_code in {301, 302}

    def test_ipv6_address_block_is_counted_per_slash_64(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """20 échecs répartis sur 20 adresses d'un même /64 bloquent tout le /64."""
        _purge_lockout(app, member_user.email, "2001:db8:5:6::", "inconnu-v6@test.com")

        for n in range(1, 21):
            _login(client, "inconnu-v6@test.com", "mauvais", ip=f"2001:db8:5:6::{n:x}")

        refused = _login(client, member_user.email, "motdepasse123", ip="2001:db8:5:6::ff")
        assert refused.status_code == 200
        assert "Adresse email ou mot de passe incorrect" in refused.data.decode()

    def test_ip_blocked_at_twenty_failures(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """Une adresse réseau à 20 échecs est bloquée, quel que soit le compte visé."""
        ip_x = "203.0.113.31"
        ip_y = "203.0.113.32"
        _purge_lockout(app, ip_x, ip_y, member_user.email)

        for _ in range(20):
            # Comptes inexistants : le blocage porte sur le réseau, pas le compte.
            _login(client, "inconnu-pour-ip@test.com", "mauvais", ip=ip_x)

        refused = _login(client, member_user.email, "motdepasse123", ip=ip_x)
        assert refused.status_code == 200
        assert "Adresse email ou mot de passe incorrect" in refused.data.decode()

        # Depuis une autre adresse réseau, la connexion fonctionne.
        ok = _login(client, member_user.email, "motdepasse123", ip=ip_y)
        assert ok.status_code in {301, 302}

    def test_success_resets_the_counter_of_its_address(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """Un succès remet à zéro le compteur de son adresse : pas de verrouillage différé."""
        ip_a = "203.0.113.41"
        _purge_lockout(app, member_user.email, ip_a)

        for _ in range(4):
            _login(client, member_user.email, "mauvais", ip=ip_a)
        ok = _login(client, member_user.email, "motdepasse123", ip=ip_a)
        assert ok.status_code in {301, 302}

        # Client frais : « client » est connecté après `ok`, et /auth/login
        # ignore la soumission d'une session déjà connectée (redirect) — les
        # échecs du second round doivent venir d'une session anonyme.
        c2 = app.test_client()
        # Sans remise à zéro, ces 4 échecs s'ajouteraient aux 4 précédents
        # (8 ≥ 5) et verrouilleraient le compte pour cette adresse.
        for _ in range(4):
            _login(c2, member_user.email, "mauvais", ip=ip_a)
        ok2 = _login(c2, member_user.email, "motdepasse123", ip=ip_a)
        assert ok2.status_code in {301, 302}

    def test_success_does_not_reset_the_ip_counter(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        """Revue, point de logique 2 : un succès ne remet PAS à zéro le
        compteur d'adresse réseau (il expire avec sa fenêtre de 15 minutes).
        19 échecs + 1 succès + 1 échec depuis la même adresse → 20 → blocage.
        (Ancienne propriété « le succès efface le compteur IP » : corrigée —
        quiconque possède un compte pouvait sinon empêcher son adresse
        d'atteindre les 20 échecs.)"""
        ip_a = "203.0.113.51"
        unknown = "inconnu-compteur@test.com"
        _purge_lockout(app, ip_a, unknown, member_user.email)

        for _ in range(19):
            _login(client, unknown, "mauvais", ip=ip_a)
        ok = _login(client, member_user.email, "motdepasse123", ip=ip_a)
        assert ok.status_code in {301, 302}

        # Le succès n'a pas remis le compteur ip_a à zéro : le 20e échec
        # (client frais) bloque l'adresse, même compte ou pas.
        c2 = app.test_client()
        _login(c2, unknown, "mauvais", ip=ip_a)
        blocked = _login(c2, member_user.email, "motdepasse123", ip=ip_a)
        assert blocked.status_code == 200
        assert "Adresse email ou mot de passe incorrect" in blocked.data.decode()


# ---------------------------------------------------------------------------
# §3 — Invalidation des sessions et des jetons (MD-3)
# ---------------------------------------------------------------------------


def _change_password(client: FlaskClient, current: str, new: str):
    return client.post(
        "/auth/change-password",
        data={
            "current_password": current,
            "new_password": new,
            "new_password_confirm": new,
        },
        follow_redirects=False,
    )


def _api_token(app: Flask, user_id: int, name: str = "lot1-test") -> str:
    """Crée un jeton d'API en base et renvoie son clair (une seule fois)."""
    from app.models.api_token import ApiToken

    plaintext, token = ApiToken.generate(name=name, user_id=user_id)
    with app.app_context():
        _db.session.add(token)
        _db.session.commit()
    return plaintext


class TestSessionInvalidation:
    """Un changement de mot de passe ferme les sessions et révoque les jetons."""

    def test_password_change_closes_other_sessions(self, app: Flask, member_user: UserInfo) -> None:
        """Session ouverte → changement → l'ancienne session est refusée ;
        la session ayant fait le changement reste valable."""
        c1 = app.test_client()
        c2 = app.test_client()
        _login(c1, member_user.email, "motdepasse123")
        _login(c2, member_user.email, "motdepasse123")
        assert c1.get("/").status_code == 200

        posted = _change_password(c1, "motdepasse123", "change-de-mot-de-passe-1")
        assert posted.status_code in {301, 302}

        # L'autre session est fermée : page protégée → connexion.
        refused = c2.get("/", follow_redirects=False)
        assert refused.status_code in {301, 302}
        assert "/auth/login" in refused.headers["Location"]

        # L'appareil ayant fait le changement reste connecté.
        assert c1.get("/").status_code == 200

    def test_password_change_revokes_api_tokens(self, app: Flask, bureau_user: UserInfo) -> None:
        """Jeton d'API créé avant le changement → refusé après."""
        plaintext = _api_token(app, bureau_user.id)
        headers = {"Authorization": f"Bearer {plaintext}"}

        client = app.test_client()
        assert client.get("/api/v1/members", headers=headers).status_code == 200

        _login(client, bureau_user.email, "motdepasse123")
        posted = _change_password(client, "motdepasse123", "nouveau-mot-de-passe-2")
        assert posted.status_code in {301, 302}

        refused = client.get("/api/v1/members", headers=headers)
        assert refused.status_code == 401
        assert "révoqué" in refused.get_json()["message"]

    def test_admin_reset_revokes_tokens_and_sessions(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        member_user: UserInfo,
    ) -> None:
        """Changement « par le bureau » : sessions et jetons du compte visé fermés."""
        plaintext = _api_token(app, member_user.id, name="lot1-reset")
        headers = {"Authorization": f"Bearer {plaintext}"}
        c_member = app.test_client()
        _login(c_member, member_user.email, "motdepasse123")

        response = bureau_client.post(
            f"/auth/reset-password-admin/{member_user.id}", follow_redirects=False
        )
        assert response.status_code in {301, 302}

        refused = c_member.get("/", follow_redirects=False)
        assert refused.status_code in {301, 302}
        assert "/auth/login" in refused.headers["Location"]

        api_client = app.test_client()
        assert api_client.get("/api/v1/members", headers=headers).status_code == 401


# ---------------------------------------------------------------------------
# §4 — Liens construits sur l'adresse configurée (MD-4)
# ---------------------------------------------------------------------------


class TestTaskQueueCarriesNoToken:
    """Aucun lien d'activation ou de réinitialisation ne transite par la file Celery."""

    def test_queued_task_arguments_carry_no_link(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo, monkeypatch
    ) -> None:
        from celery.app.task import Task

        queued: list[tuple[str, object, object]] = []

        def record_apply_async(self, args=None, kwargs=None, **options):
            queued.append((self.name, args, kwargs))

        monkeypatch.setattr(Task, "apply_async", record_apply_async)
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "File",
                "last_name": "Sansjeton",
                "email": "file-sans-jeton@test.com",
                "role": "member",
            },
        )
        app.test_client().post("/auth/forgot-password", data={"email": member_user.email})

        assert len(queued) == 2
        for name, args, kwargs in queued:
            assert "/auth/" not in repr((args, kwargs)), f"{name} transporte un lien : {args!r}"


class TestConfiguredBaseURL:
    """Les liens des e-mails utilisent TASK_BASE_URL, jamais le Host de la requête."""

    def test_reset_link_ignores_forged_host(
        self, app: Flask, member_user: UserInfo, monkeypatch, client: FlaskClient
    ) -> None:
        captured = _capture_reset_urls(app, monkeypatch)
        client.post(
            "/auth/forgot-password",
            data={"email": member_user.email},
            environ_base={"HTTP_HOST": "evil.example", "HTTP_X_FORWARDED_HOST": "evil.example"},
            follow_redirects=False,
        )

        assert len(captured) == 1
        base = app.config["TASK_BASE_URL"]
        assert base
        assert captured[0].startswith(base)
        assert "evil.example" not in captured[0]

    def test_activation_link_ignores_forged_host(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Host",
                "last_name": "Forgé",
                "email": "host-forge@test.com",
                "role": "member",
            },
            environ_base={"HTTP_HOST": "evil.example", "HTTP_X_FORWARDED_HOST": "evil.example"},
            follow_redirects=False,
        )

        assert len(captured_emails) == 1
        body = captured_emails[0][2]
        token = _activation_token_from_body(body)
        base = app.config["TASK_BASE_URL"]
        assert f"{base}/auth/activate/{token}" in body
        assert "evil.example" not in body

    def test_missing_task_base_url_refuses_and_logs(
        self,
        app: Flask,
        member_user: UserInfo,
        bureau_client: FlaskClient,
        monkeypatch,
        captured_emails,
        caplog,
    ) -> None:
        """TASK_BASE_URL absente : aucun lien construit, échec journalisé."""

        reset_urls = _capture_reset_urls(app, monkeypatch)
        monkeypatch.setitem(app.config, "TASK_BASE_URL", "")

        client = app.test_client()
        client.post(
            "/auth/forgot-password",
            data={"email": member_user.email},
            follow_redirects=False,
        )
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Sans",
                "last_name": "Base",
                "email": "sans-base@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )

        assert reset_urls == []
        assert captured_emails == []
        assert "TASK_BASE_URL" in caplog.text


# ---------------------------------------------------------------------------
# §5 — Durée de session (MD-5)
# ---------------------------------------------------------------------------


def _stale_session_cookie(app: Flask, client: FlaskClient, age_seconds: int) -> str:
    """Re-signe la session courante avec un timestamp vieilli de *age_seconds*."""
    import time

    with client.session_transaction() as sess:
        data = dict(sess)
    # Existe au runtime (SecureCookieSessionInterface) ; stubs Flask incomplets.
    # ty: ignore[missing-attribute]
    serializer = app.session_interface.get_signing_serializer(app)
    assert serializer is not None
    real_time = time.time
    try:
        # Monkey-patch builtin stdlib : ty rejette l'assignation directe d'un callable
        # utilisateur sur un attribut de module, même au type identique (vérifié).
        time.time = lambda: real_time() - age_seconds  # ty: ignore[invalid-assignment]
        return serializer.dumps(data)
    finally:
        time.time = real_time


class TestSessionLifetime:
    """Session de 24 h ; « Se souvenir de moi » : 30 jours."""

    def test_session_older_than_24h_is_refused(self, app: Flask, member_user: UserInfo) -> None:
        c = app.test_client()
        _login(c, member_user.email, "motdepasse123")
        assert c.get("/").status_code == 200

        stale = _stale_session_cookie(app, c, 25 * 3600)
        c2 = app.test_client()
        c2.set_cookie("session", stale)
        refused = c2.get("/", follow_redirects=False)
        assert refused.status_code in {301, 302}
        assert "/auth/login" in refused.headers["Location"]

    def test_remember_me_cookie_lasts_30_days(self, app: Flask, member_user: UserInfo) -> None:
        """Fenêtre de 30 jours : un cookie de 29 jours est encore valide,
        un cookie de 31 jours a expiré (caducité côté navigateur)."""
        from email.utils import parsedate_to_datetime

        c = app.test_client()
        resp = c.post(
            "/auth/login",
            data={"email": member_user.email, "password": "motdepasse123", "remember_me": "y"},
            follow_redirects=False,
        )
        assert resp.status_code in {301, 302}
        header = next(
            h for h in resp.headers.getlist("Set-Cookie") if h.startswith("remember_token=")
        )
        expires_part = next(p for p in header.split(";") if p.strip().startswith("Expires="))
        expires_at = parsedate_to_datetime(expires_part.split("=", 1)[1].strip())
        delta = expires_at - datetime.now(UTC)
        assert timedelta(days=29) < delta <= timedelta(days=30, minutes=5)

    def test_remember_me_revives_an_expired_session(
        self, app: Flask, member_user: UserInfo
    ) -> None:
        """Le cookie « se souvenir de moi » reconnecte après l'expiration
        de la session (jour ≤ 30)."""
        c = app.test_client()
        resp = c.post(
            "/auth/login",
            data={"email": member_user.email, "password": "motdepasse123", "remember_me": "y"},
            follow_redirects=False,
        )
        header = next(
            h for h in resp.headers.getlist("Set-Cookie") if h.startswith("remember_token=")
        )
        value = header.split(";")[0].split("=", 1)[1]

        c2 = app.test_client()
        c2.set_cookie("remember_token", value)
        # Aucun cookie de session : simule l'expiration à 24 h (jour ≤ 30).
        assert c2.get("/").status_code == 200


# ---------------------------------------------------------------------------
# §6 — Changement de mot de passe imposé
# ---------------------------------------------------------------------------


def _create_must_change_user(app: Flask, email: str, role: UserRole = UserRole.MEMBER) -> None:
    with app.app_context():
        user = User(
            email=email,
            first_name="Forcé",
            last_name="Changement",
            role=role,
            must_change_password=True,
        )
        user.set_password("motdepasse123")
        _db.session.add(user)
        _db.session.commit()
        _db.session.remove()


class TestForcedPasswordChange:
    """Un compte à changer est redirigé jusqu'au changement effectif."""

    def test_member_is_redirected_on_protected_pages(self, app: Flask, client: FlaskClient) -> None:
        _create_must_change_user(app, "force@test.com")
        _login(client, "force@test.com", "motdepasse123")
        for path in ("/documents/", "/events/", "/members/profile"):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code in {301, 302}, path
            assert "/auth/change-password" in resp.headers["Location"], path

    def test_bureau_account_with_must_change_is_redirected(
        self, app: Flask, client: FlaskClient
    ) -> None:
        """Bullet « un compte du bureau dans cet état obtient la redirection sur
        /auth/register » : ambiguïté documentée au rapport. Test : /auth/register
        n'est pas une page exclue ; le compte du bureau y est redirigé vers la
        page de changement comme partout ailleurs."""
        _create_must_change_user(app, "force-bureau@test.com", UserRole.BUREAU)
        _login(client, "force-bureau@test.com", "motdepasse123")
        resp = client.get("/auth/register", follow_redirects=False)
        assert resp.status_code in {301, 302}
        assert "/auth/change-password" in resp.headers["Location"]

    def test_api_refuses_with_403(self, app: Flask, client: FlaskClient) -> None:
        _create_must_change_user(app, "force-api@test.com", UserRole.BUREAU)
        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email="force-api@test.com")
            ).scalar_one()
            user_id = user.id
        plaintext = _api_token(app, user_id)

        resp = client.get("/api/v1/members", headers={"Authorization": f"Bearer {plaintext}"})
        assert resp.status_code == 403
        assert "mot de passe" in resp.get_json()["message"].lower()

    def test_change_page_and_logout_respond_normally(self, app: Flask, client: FlaskClient) -> None:
        _create_must_change_user(app, "force-libre@test.com")
        _login(client, "force-libre@test.com", "motdepasse123")
        assert client.get("/auth/change-password").status_code == 200
        resp = client.get("/auth/logout", follow_redirects=False)
        assert resp.status_code in {301, 302}

    def test_check_is_per_request_not_only_at_login(
        self, app: Flask, member_user: UserInfo, client: FlaskClient
    ) -> None:
        _login(client, member_user.email, "motdepasse123")
        assert client.get("/documents/").status_code == 200

        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email=member_user.email)
            ).scalar_one()
            user.must_change_password = True
            _db.session.commit()

        resp = client.get("/documents/", follow_redirects=False)
        assert resp.status_code in {301, 302}
        assert "/auth/change-password" in resp.headers["Location"]

    def test_access_resumes_after_change(self, app: Flask, client: FlaskClient) -> None:
        _create_must_change_user(app, "force-final@test.com")
        _login(client, "force-final@test.com", "motdepasse123")
        posted = _change_password(client, "motdepasse123", "apres-changement-123")
        assert posted.status_code in {301, 302}
        assert client.get("/documents/").status_code == 200


# ---------------------------------------------------------------------------
# §7 — Redis indisponible ne bloque pas la connexion
# ---------------------------------------------------------------------------


class TestLimiterResilience:
    """Un stockage de limitation en panne n'empêche pas le site de répondre."""

    def test_login_page_200_when_rate_limit_storage_is_down(self, app: Flask, caplog) -> None:
        import functools
        import logging

        from flask_limiter import Limiter as LimiterClass

        from app.extensions import limiter

        # Le limiteur est un singleton déjà « désactivé » sur l'app de test
        # (aucun hook enregistré). On le ré-active pour cette requête seulement :
        # Flask interdit d'enregistrer des hooks après la première requête,
        # d'où le temporary reset de _got_first_request et la suppression
        # manuelle des trois hooks dans le finally.
        saved = (
            limiter.enabled,
            limiter.initialized,
            limiter._storage,
            limiter._limiter,
            limiter._storage_dead,
            limiter._fallback_limiter,
            limiter._in_memory_fallback_enabled,
            app._got_first_request,
            app.config.get("RATELIMIT_STORAGE_URI"),
        )
        app.config["RATELIMIT_ENABLED"] = True
        # Port 1 : aucun service — la connexion est refusée immédiatement.
        app.config["RATELIMIT_STORAGE_URI"] = "redis://127.0.0.1:1/0"
        try:
            app._got_first_request = False
            limiter.init_app(app)
            with app.test_client() as c:
                response = c.get("/auth/login")
            assert response.status_code == 200
            # L'échec est signalé dans les journaux (repli en mémoire).
            assert any(
                r.name == "flask-limiter" and r.levelno >= logging.WARNING for r in caplog.records
            )
        finally:
            app.before_request_funcs[None].remove(limiter._check_request_limit)
            app.after_request_funcs[None] = [
                f
                for f in app.after_request_funcs[None]
                if not (
                    isinstance(f, functools.partial)
                    # Attribut manganésé Flask-Limiter : existe au runtime, absent des stubs.
                    # ty: ignore[missing-attribute]
                    and f.func is LimiterClass._Limiter__inject_headers
                )
            ]
            # Attribut manganésé Flask-Limiter : existe au runtime, absent des stubs.
            # ty: ignore[missing-attribute]
            app.teardown_request_funcs[None].remove(limiter._Limiter__release_context)
            (
                limiter.enabled,
                limiter.initialized,
                limiter._storage,
                limiter._limiter,
                limiter._storage_dead,
                limiter._fallback_limiter,
                limiter._in_memory_fallback_enabled,
                app._got_first_request,
            ) = saved[:8]
            app.config["RATELIMIT_STORAGE_URI"] = saved[8]
            app.config["RATELIMIT_ENABLED"] = False
            app.extensions["limiter"].discard(limiter)


# ---------------------------------------------------------------------------
# Revue indépendante (2026-12-06) — défauts 1-2, points de logique 1-5
# ---------------------------------------------------------------------------


def _remember_cookie_value(resp) -> str:
    """Valeur du cookie « remember_token » posé par la réponse (Set-Cookie)."""
    header = next(h for h in resp.headers.getlist("Set-Cookie") if h.startswith("remember_token="))
    return header.split(";")[0].split("=", 1)[1]


def _login_remember(client: FlaskClient, email: str, password: str):
    """Connexion avec « Se souvenir de moi » ; renvoie la réponse brute."""
    return client.post(
        "/auth/login",
        data={"email": email, "password": password, "remember_me": "y"},
        follow_redirects=False,
    )


def _assert_cookie_refused(app: Flask, cookie_value: str) -> None:
    """Un client qui ne présente QUE le cookie remember doit être refusé."""
    c2 = app.test_client()
    c2.set_cookie("remember_token", cookie_value)
    refused = c2.get("/members/profile", follow_redirects=False)
    assert refused.status_code in {301, 302}
    assert "/auth/login" in refused.headers["Location"]


class TestRememberCookieDiesOnPasswordChange:
    """Revue, défaut 1 : un cookie « Se souvenir de moi » émis avant le
    dernier changement de mot de passe ne rouvre plus la session — les trois
    chemins de changement (personne, lien, bureau) doivent le tuer."""

    def test_change_by_the_person_kills_the_cookie(self, app: Flask, member_user: UserInfo) -> None:
        c1 = app.test_client()
        resp = _login_remember(c1, member_user.email, "motdepasse123")
        assert resp.status_code in {301, 302}
        cookie = _remember_cookie_value(resp)

        posted = _change_password(c1, "motdepasse123", "tue-remember-123")
        assert posted.status_code in {301, 302}

        _assert_cookie_refused(app, cookie)

    def test_reset_by_link_kills_the_cookie(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        reset_urls = _capture_reset_urls(app, monkeypatch)

        c1 = app.test_client()
        resp = _login_remember(c1, member_user.email, "motdepasse123")
        assert resp.status_code in {301, 302}
        cookie = _remember_cookie_value(resp)

        anon = app.test_client()
        anon.post("/auth/forgot-password", data={"email": member_user.email})
        assert len(reset_urls) == 1
        token = reset_urls[0].rsplit("/", 1)[-1]
        chosen = "reset-par-lien-123"
        reset = anon.post(
            f"/auth/reset-password/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert reset.status_code in {301, 302}

        _assert_cookie_refused(app, cookie)

    def test_bureau_reset_kills_the_cookie(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo
    ) -> None:
        c1 = app.test_client()
        resp = _login_remember(c1, member_user.email, "motdepasse123")
        assert resp.status_code in {301, 302}
        cookie = _remember_cookie_value(resp)

        posted = bureau_client.post(
            f"/auth/reset-password-admin/{member_user.id}", follow_redirects=False
        )
        assert posted.status_code in {301, 302}

        _assert_cookie_refused(app, cookie)


class TestActivationTokenAtomic:
    """Revue, défaut 2 : deux soumissions simultanées du même jeton —
    une seule consomme le jeton, l'autre voit « lien plus valable »."""

    def test_concurrent_submissions_only_one_succeeds(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Double",
                "last_name": "Soumission",
                "email": "double@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        # Isolation : purge des compteurs de 127.0.0.1 (adresse commune des
        # clients de test) et de l'email — des runs répétés dans la fenêtre de
        # 15 minutes pourraient bloquer l'adresse et fausser les tentatives
        # de connexion de vérification ci-dessous.
        _purge_lockout(app, "127.0.0.1", "double@test.com")

        barrier = threading.Barrier(2)
        results: dict[str, object] = {}
        passwords = {"a": "premier-choix-111", "b": "second-choix-222"}

        def submit(key: str) -> None:
            c = app.test_client()
            barrier.wait()
            results[key] = c.post(
                f"/auth/activate/{token}",
                data={
                    "new_password": passwords[key],
                    "new_password_confirm": passwords[key],
                },
                follow_redirects=False,
            )

        threads = [threading.Thread(target=submit, args=(k,)) for k in passwords]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        codes = []
        for r in results.values():
            code = getattr(r, "status_code", None)
            assert code is not None
            codes.append(code)
        codes.sort()
        # Une soumission réussit (302), l'autre reçoit la page « lien plus
        # valable » (200) — jamais deux succès.
        assert codes == [200, 302]

        # Seul le mot de passe du gagnant fonctionne. Un client FRAIS par
        # tentative : réutiliser un seul client laisserait la seconde
        # tentative (« déjà connecté » → 302) compter comme réussie — ce
        # défaut de harnais rendait ce test instable (~50 % des runs, découvert
        # en écrivant le test de concurrence équivalent pour le lien de
        # réinitialisation). La propriété vérifiée est inchangée.
        working = [
            pw
            for pw in passwords.values()
            if _login(app.test_client(), "double@test.com", pw).status_code in {301, 302}
        ]
        assert len(working) == 1


class TestActivationReplacesSession:
    """Revue, point 4 : un visiteur déjà connecté sur un autre compte est
    déconnecté explicitement avant de connecter le compte activé — son cookie
    « Se souvenir de moi » est effacé, la session n'est pas remplacée en
    silence."""

    def test_activation_logs_out_the_previous_account(
        self, app: Flask, bureau_user: UserInfo, bureau_client: FlaskClient, captured_emails
    ) -> None:
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Remplace",
                "last_name": "Session",
                "email": "remplace@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        # Visiteur connecté au bureau « Se souvenir de moi ».
        visitor = app.test_client()
        resp = _login_remember(visitor, bureau_user.email, "motdepasse123")
        assert resp.status_code in {301, 302}
        assert _remember_cookie_value(resp)

        chosen = "activation-remplace-1"
        posted = visitor.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}

        # La session courante est celle du compte activé (membre) : la page
        # bureau répond 403.
        assert visitor.get("/auth/register").status_code == 403
        # Le cookie remember du compte précédent a été effacé (déconnexion
        # explicite), pas laissé en place.
        clears = [
            h
            for h in posted.headers.getlist("Set-Cookie")
            if h.startswith("remember_token=;") or "Max-Age=0" in h
        ]
        assert clears, "le cookie remember du compte précédent n'a pas été effacé"


class TestActivationEmailFailure:
    """Revue, point de logique 1 : TASK_BASE_URL absente → aucun e-mail ne
    part ; la création/réinitialisation est annulée et le bureau est prévenu."""

    def test_register_without_task_base_url_creates_no_account(
        self, app: Flask, bureau_client: FlaskClient, monkeypatch, captured_emails
    ) -> None:
        monkeypatch.setitem(app.config, "TASK_BASE_URL", "")
        resp = bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Jamais",
                "last_name": "Créé",
                "email": "jamais@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 200
        assert captured_emails == []
        # Compte NON créé.
        assert _user_snapshot(app, "jamais@test.com") == {}
        # html.unescape : les flash passent par {{ message }} (apostrophes
        # échappées en &#39;).
        assert "n'a pas été créé" in html.unescape(resp.data.decode())

    def test_admin_reset_without_task_base_url_rolls_back(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo, monkeypatch
    ) -> None:
        monkeypatch.setitem(app.config, "TASK_BASE_URL", "")
        resp = bureau_client.post(
            f"/auth/reset-password-admin/{member_user.id}", follow_redirects=True
        )
        assert resp.status_code == 200
        assert "n'a pas été réinitialisé" in html.unescape(resp.data.decode())
        # L'ancien mot de passe fonctionne toujours : la réinitialisation a
        # été annulée (rollback), pas seulement l'e-mail.
        fresh = app.test_client()
        assert _login(fresh, member_user.email, "motdepasse123").status_code in {301, 302}

    def test_import_without_task_base_url_creates_no_members(
        self, app: Flask, bureau_client: FlaskClient, monkeypatch, captured_emails
    ) -> None:
        monkeypatch.setitem(app.config, "TASK_BASE_URL", "")
        csv_bytes = (
            b"first_name,last_name,email,phone,address,gender,role\n"
            b"Jean,Lefevre,jean-import@test.com,,,,,member\n"
        )
        resp = bureau_client.post(
            "/members/import",
            data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert captured_emails == []
        # Comptes NON créés (annulés après le commit, car inutilisables).
        assert _user_snapshot(app, "jean-import@test.com") == {}
        assert "n'ont pas été créés" in html.unescape(resp.data.decode())


class TestRememberCookieLifetime:
    """Revue, test e) : « Se souvenir de moi » de 31 jours refusé, 29 jours
    accepté — la date d'émission est portée par le cookie signé côté serveur,
    vérifiée à la revalidation."""

    def _cookie_issued_days_ago(self, app: Flask, email: str, days: int) -> str:
        from app.extensions import build_remember_cookie_value

        with app.app_context():
            user = _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one()
            uid, version = user.id, user.session_version
        return build_remember_cookie_value(uid, version, int(time.time()) - days * 86400)

    def test_remember_cookie_31_days_old_refused(self, app: Flask, member_user: UserInfo) -> None:
        cookie = self._cookie_issued_days_ago(app, member_user.email, 31)
        _assert_cookie_refused(app, cookie)

    def test_remember_cookie_29_days_old_accepted(self, app: Flask, member_user: UserInfo) -> None:
        cookie = self._cookie_issued_days_ago(app, member_user.email, 29)
        c2 = app.test_client()
        c2.set_cookie("remember_token", cookie)
        assert c2.get("/members/profile").status_code == 200


# ---------------------------------------------------------------------------
# Revue 2026-12-06 — second passage : corrections 1 à 6
# ---------------------------------------------------------------------------


class TestResetLinkCannotClearIpBlock:
    """Correction 1 : un visiteur non identifié ne doit jamais pouvoir
    effacer le blocage d'une adresse réseau — un lien de réinitialisation
    ouvert depuis l'adresse bloquée est refusé, le compteur subsiste."""

    def test_reset_link_from_blocked_ip_is_refused(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        import redis as _redis

        ip_x = "203.0.113.61"
        ip_y = "203.0.113.62"
        unknown = "inconnu-blocage-resume@test.com"
        _purge_lockout(app, ip_x, ip_y, unknown, member_user.email)

        # 20 échecs depuis ip_x (compte inexistant) : l'adresse est bloquée.
        setup = app.test_client()
        for _ in range(20):
            _login(setup, unknown, "mauvais", ip=ip_x)

        reset_urls = _capture_reset_urls(app, monkeypatch)

        # Lien de réinitialisation demandé, puis ouvert depuis la MÊME adresse.
        c = app.test_client()
        c.post(
            "/auth/forgot-password",
            data={"email": member_user.email},
            environ_base={"REMOTE_ADDR": ip_x},
        )
        assert len(reset_urls) == 1
        token = reset_urls[0].rsplit("/", 1)[-1]
        chosen = "refuse-par-reseau-123"
        refused = c.post(
            f"/auth/reset-password/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            environ_base={"REMOTE_ADDR": ip_x},
            follow_redirects=True,
        )
        assert refused.status_code == 200
        # Refus avec le message neutre de la correction 4 (troisième passage) :
        # ni email ni mot de passe n'ont été fournis — l'ancien message générique
        # de connexion (« Adresse email ou mot de passe incorrect. ») était
        # incohérent ici ; le formulaire n'est pas affiché depuis une adresse
        # bloquée.
        body = html.unescape(refused.data.decode())
        assert "ne peut pas être traitée depuis cette connexion" in body

        # Le compteur d'adresse réseau n'a PAS été effacé.
        r = _redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
        fail_count = r.get(f"login_fail_ip:{ip_x}")
        assert fail_count is not None
        assert int(fail_count) >= 20

        # Le mot de passe n'a pas changé : l'ancien fonctionne depuis une
        # autre adresse réseau, le nouveau non.
        fresh = app.test_client()
        assert _login(fresh, member_user.email, "motdepasse123", ip=ip_y).status_code in {301, 302}
        c2 = app.test_client()
        bad = _login(c2, member_user.email, chosen, ip=ip_y)
        assert "incorrect" in bad.data.decode()


class TestActivationClosesSessionsAndTokens:
    """Correction 2 : l'activation par lien est un changement de mot de passe
    — les sessions ouvertes avant l'activation sont fermées et les jetons
    d'API du compte révoqués."""

    def test_activation_closes_old_session_and_revokes_token(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Session",
                "last_name": "Fermée",
                "email": "session-fermee@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        with app.app_context():
            u = _db.session.execute(
                _db.select(User).filter_by(email="session-fermee@test.com")
            ).scalar_one()
            uid, version_before = u.id, u.session_version
            _db.session.remove()

        # Jeton d'API créé AVANT l'activation.
        plaintext = _api_token(app, uid)
        headers = {"Authorization": f"Bearer {plaintext}"}
        api = app.test_client()
        # Avant activation : jeton accepté, compte en attente (403, pas 401).
        assert api.get("/api/v1/members", headers=headers).status_code == 403

        # Session ouverte AVANT l'activation (tampon = version d'alors).
        c_old = app.test_client()
        with c_old.session_transaction() as sess:
            sess["_user_id"] = str(uid)
            sess["_fresh"] = True
            sess["session_version"] = version_before
        # Reconnue : redirection vers le changement de mot de passe imposé.
        pending = c_old.get("/members/profile", follow_redirects=False)
        assert pending.status_code in {301, 302}
        assert "/auth/change-password" in pending.headers["Location"]

        # Activation par lien.
        chosen = "active-session-fermee-1"
        c_act = app.test_client()
        posted = c_act.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}

        # Session ouverte avant l'activation : fermée (redirection connexion).
        refused = c_old.get("/members/profile", follow_redirects=False)
        assert refused.status_code in {301, 302}
        assert "/auth/login" in refused.headers["Location"]

        # Jeton d'API créé avant l'activation : révoqué.
        revoked = api.get("/api/v1/members", headers=headers)
        assert revoked.status_code == 401
        assert "révoqué" in revoked.get_json()["message"]


class TestBrokerOutage:
    """Correction 3 : une panne du courtier de tâches ne doit pas produire
    une erreur 500 — l'échec de mise en file est traité comme l'absence de
    TASK_BASE_URL (aucun compte créé ou réinitialisé, bureau prévenu)."""

    @staticmethod
    def _broker_down(monkeypatch) -> None:
        import app.tasks.notifications as notifications

        def broker_down(*args, **kwargs):
            raise ConnectionError("courtier indisponible")

        monkeypatch.setattr(notifications.send_activation_email_task, "delay", broker_down)

    def test_register_with_broker_down_creates_no_account(
        self, app: Flask, bureau_client: FlaskClient, monkeypatch
    ) -> None:
        self._broker_down(monkeypatch)
        resp = bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Courtier",
                "last_name": "HorsService",
                "email": "courtier-hs@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 200  # surtout pas 500
        assert _user_snapshot(app, "courtier-hs@test.com") == {}
        assert "n'a pas été créé" in html.unescape(resp.data.decode())

    def test_import_with_broker_down_names_affected_members(
        self, app: Flask, bureau_client: FlaskClient, monkeypatch, captured_emails
    ) -> None:
        self._broker_down(monkeypatch)
        csv_bytes = (
            b"first_name,last_name,email,phone,address,gender,role\n"
            b"Jean,Lefevre,jean-broker@test.com,,,,,member\n"
            b"Marie,Contin,marie-broker@test.com,,,,,member\n"
        )
        resp = bureau_client.post(
            "/members/import",
            data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        body = html.unescape(resp.data.decode())
        # Le message nomme les membres concernés.
        assert "Jean Lefevre" in body
        assert "Marie Contin" in body
        assert "n'ont pas été créés" in body
        assert captured_emails == []
        # Comptes annulés (inutilisables : mot de passe inconnu, aucun lien).
        assert _user_snapshot(app, "jean-broker@test.com") == {}
        assert _user_snapshot(app, "marie-broker@test.com") == {}


class TestRememberCookieFlags:
    """Correction 4 : le cookie « Se souvenir de moi » porte les mêmes
    protections que le cookie de session (Secure, SameSite)."""

    def test_production_config_aligns_remember_cookie_with_session_cookie(self) -> None:
        from app.config import Config, ProductionConfig, TestingConfig

        assert Config.REMEMBER_COOKIE_SECURE is True
        assert Config.REMEMBER_COOKIE_SAMESITE == Config.SESSION_COOKIE_SAMESITE
        # La production hérite des valeurs de Config.
        assert ProductionConfig.REMEMBER_COOKIE_SECURE is True
        assert ProductionConfig.REMEMBER_COOKIE_SAMESITE == "Lax"
        # Configuration de test : client HTTP brut — comme SESSION_COOKIE_SECURE.
        assert TestingConfig.REMEMBER_COOKIE_SECURE is False

    def test_remember_cookie_carries_secure_and_samesite(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        monkeypatch.setitem(app.config, "REMEMBER_COOKIE_SECURE", True)
        monkeypatch.setitem(app.config, "REMEMBER_COOKIE_SAMESITE", "Lax")
        resp = _login_remember(app.test_client(), member_user.email, "motdepasse123")
        assert resp.status_code in {301, 302}
        header = next(
            h for h in resp.headers.getlist("Set-Cookie") if h.startswith("remember_token=")
        )
        assert "Secure" in header
        assert "SameSite=Lax" in header


class TestUnstampedSessionLogged:
    """Correction 5 : la branche de repli « session sans tampon → tamponner
    avec la version courante » journalise son usage (identifiant utilisateur)."""

    def test_unstamped_session_fallback_is_logged(
        self, app: Flask, member_user: UserInfo, caplog
    ) -> None:
        import logging

        c = app.test_client()
        with c.session_transaction() as sess:
            sess["_user_id"] = str(member_user.id)
            sess["_fresh"] = True
        with caplog.at_level(logging.WARNING):
            resp = c.get("/members/profile")
        assert resp.status_code == 200
        assert str(member_user.id) in caplog.text


# ---------------------------------------------------------------------------
# Revue 2026-12-06 — troisième passage : corrections 1-6 sur le lien de
# réinitialisation de mot de passe (mécanisme distinct du lien d'activation)
# ---------------------------------------------------------------------------


class TestResetLinkAtomic:
    """Correction 1 : le lien de réinitialisation est consommé de façon
    atomique — deux soumissions simultanées portant le même lien : une seule
    réussit, l'autre est refusée sans changer le mot de passe ni fermer de
    session."""

    def test_concurrent_reset_submissions_only_one_succeeds(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        reset_urls = _capture_reset_urls(app, monkeypatch)
        anon = app.test_client()
        # Isolation : 127.0.0.1 est l'adresse commune des clients de test par
        # défaut — des runs répétés dans la fenêtre de 15 minutes pourraient y
        # faire atteindre 20 échecs et bloquer ces POST (comportement §2,
        # documenté au rapport, correction 7). Purge au départ du test.
        _purge_lockout(app, "127.0.0.1", member_user.email)
        anon.post("/auth/forgot-password", data={"email": member_user.email})
        assert len(reset_urls) == 1
        token = reset_urls[0].rsplit("/", 1)[-1]

        barrier = threading.Barrier(2)
        results: dict[str, object] = {}
        passwords = {"a": "reset-concurrent-111", "b": "reset-concurrent-222"}

        def submit(key: str) -> None:
            c = app.test_client()
            barrier.wait()
            results[key] = c.post(
                f"/auth/reset-password/{token}",
                data={
                    "new_password": passwords[key],
                    "new_password_confirm": passwords[key],
                },
                follow_redirects=True,
            )

        threads = [threading.Thread(target=submit, args=(k,)) for k in passwords]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        bodies = {
            k: html.unescape(getattr(results.get(k), "data", b"").decode()) for k in passwords
        }
        successes = [k for k, b in bodies.items() if "a été réinitialisé" in b]
        refusals = [k for k, b in bodies.items() if "invalide ou expiré" in b]
        # Une seule soumission réussit, l'autre est refusée — jamais deux succès.
        assert len(successes) == 1, f"deux succès simultanés : {bodies}"
        assert len(refusals) == 1

        # Seul le mot de passe du gagnant fonctionne. Un client FRAIS par
        # tentative : réutiliser un seul client laisserait la seconde
        # tentative (« déjà connecté » → 302) compter comme réussie.
        working = [
            pw
            for pw in passwords.values()
            if _login(app.test_client(), member_user.email, pw).status_code in {301, 302}
        ]
        assert len(working) == 1


class TestResetTokenRandomness:
    """Correction 2 : deux demandes de réinitialisation successives donnent
    deux liens différents (part aléatoire dans le jeton) ; un nouveau lien
    invalide le précédent."""

    def test_two_consecutive_requests_give_different_links(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        reset_urls = _capture_reset_urls(app, monkeypatch)
        # Horodatage figé : avant la correction, deux demandes dans la même
        # seconde produisaient le MÊME jeton (signature de l'identifiant seul,
        # horodatage à la seconde). Figer l'heure rend le rouge déterministe.
        monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)

        # Isolation : purge de 127.0.0.1 (adresse commune des clients de test)
        # — des runs répétés dans la fenêtre de 15 minutes pourraient y faire
        # atteindre 20 échecs et servir la page « adresse bloquée » à la place
        # du refus attendu.
        _purge_lockout(app, "127.0.0.1", member_user.email)

        anon = app.test_client()
        anon.post("/auth/forgot-password", data={"email": member_user.email})
        anon.post("/auth/forgot-password", data={"email": member_user.email})
        assert len(reset_urls) == 2
        assert reset_urls[0] != reset_urls[1], "deux demandes donnent le même lien"

        token1 = reset_urls[0].rsplit("/", 1)[-1]
        token2 = reset_urls[1].rsplit("/", 1)[-1]

        # Le premier lien est refusé après la deuxième demande.
        refused = anon.post(
            f"/auth/reset-password/{token1}",
            data={"new_password": "premier-lien-333", "new_password_confirm": "premier-lien-333"},
            follow_redirects=True,
        )
        assert "invalide ou expiré" in html.unescape(refused.data.decode())

        # L'ancien mot de passe fonctionne toujours (rien n'a été changé).
        fresh = app.test_client()
        assert _login(fresh, member_user.email, "motdepasse123").status_code in {301, 302}

        # Le nouveau lien, lui, fonctionne.
        chosen = "nouveau-lien-444"
        ok = anon.post(
            f"/auth/reset-password/{token2}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=True,
        )
        assert "a été réinitialisé" in html.unescape(ok.data.decode())
        fresh2 = app.test_client()
        assert _login(fresh2, member_user.email, chosen).status_code in {301, 302}


class TestResetBlockedAddressPage:
    """Correction 4 : depuis une adresse réseau bloquée, le formulaire n'est
    pas affiché — page neutre au message exact (sans révéler si le compte
    existe) et lien vers la page de connexion."""

    def test_reset_link_from_blocked_ip_shows_neutral_page_without_form(
        self, app: Flask, member_user: UserInfo, monkeypatch
    ) -> None:
        ip_x = "203.0.113.63"
        unknown = "inconnu-page-bloquee@test.com"
        _purge_lockout(app, ip_x, unknown, member_user.email)

        # 20 échecs depuis ip_x (compte inexistant) : l'adresse est bloquée.
        setup = app.test_client()
        for _ in range(20):
            _login(setup, unknown, "mauvais", ip=ip_x)

        reset_urls = _capture_reset_urls(app, monkeypatch)
        c = app.test_client()
        c.post("/auth/forgot-password", data={"email": member_user.email})
        assert len(reset_urls) == 1
        token = reset_urls[0].rsplit("/", 1)[-1]

        # Ouverture du lien depuis la MÊME adresse bloquée.
        page = c.get(f"/auth/reset-password/{token}", environ_base={"REMOTE_ADDR": ip_x})
        assert page.status_code == 200
        raw = page.data.decode()
        body = html.unescape(raw)
        assert "ne peut pas être traitée depuis cette connexion" in body
        assert "Réessayez plus tard ou depuis une autre connexion" in body
        # Le formulaire n'est pas affiché.
        assert "<form" not in raw
        assert 'name="new_password"' not in raw
        # Un lien vers la page de connexion.
        assert "/auth/login" in raw


class TestActivationAuditTrail:
    """Correction 5 : l'activation écrit une ligne d'audit explicite (même
    format que pour un changement de mot de passe fait par la personne), avec
    l'auteur."""

    def test_activation_writes_an_explicit_audit_row(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        from app.audit import AuditAction, AuditLog

        bureau_client.post(
            "/auth/register",
            data={
                "first_name": "Trace",
                "last_name": "Audit",
                "email": "audit-trace@test.com",
                "role": "member",
            },
            follow_redirects=False,
        )
        token = _activation_token_from_body(captured_emails[0][2])

        c = app.test_client()
        chosen = "trace-audit-123"
        posted = c.post(
            f"/auth/activate/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )
        assert posted.status_code in {301, 302}

        with app.app_context():
            uid = (
                _db.session.execute(_db.select(User).filter_by(email="audit-trace@test.com"))
                .scalar_one()
                .id
            )
            row = (
                _db.session.execute(
                    _db.select(AuditLog)
                    .where(
                        AuditLog.entity_type == "users",
                        AuditLog.entity_id == uid,
                        AuditLog.user_id == uid,
                        AuditLog.action == AuditAction.UPDATE,
                    )
                    .order_by(AuditLog.id.desc())
                )
                .scalars()
                .first()
            )
        assert row is not None, "aucune ligne d'audit avec l'auteur à l'activation"
        changes = row.changes_dict
        assert changes["must_change_password"] == {"old": True, "new": False}
        assert changes["session_version"]["new"] == changes["session_version"]["old"] + 1


class TestDevelopmentConfigRememberCookie:
    """Correction 6 : « Se souvenir de moi » fonctionne sur une instance de
    développement servie en HTTP — REMEMBER_COOKIE_SECURE vaut la même valeur
    que SESSION_COOKIE_SECURE dans DevelopmentConfig (la production garde True)."""

    def test_development_config_remember_cookie_matches_session_cookie(self) -> None:
        from app.config import DevelopmentConfig

        assert DevelopmentConfig.SESSION_COOKIE_SECURE is False
        assert DevelopmentConfig.REMEMBER_COOKIE_SECURE == DevelopmentConfig.SESSION_COOKIE_SECURE


# ---------------------------------------------------------------------------
# Revue 2026-12-06 — quatrième passage : corrections 1-4
# ---------------------------------------------------------------------------


def _create_totp_user(app: Flask, email: str) -> tuple[int, str]:
    """Crée un compte avec la double authentification activée ; renvoie (id, secret)."""
    import pyotp

    secret = pyotp.random_base32()
    with app.app_context():
        user = User(
            email=email,
            first_name="Deux",
            last_name="Facteurs",
            role=UserRole.MEMBER,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        user.totp_secret = secret
        _db.session.add(user)
        _db.session.commit()
        uid = user.id
        _db.session.remove()
    return uid, secret


def _totp_code(secret: str) -> str:
    import pyotp

    return pyotp.TOTP(secret).now()


def _start_pending_2fa(client: FlaskClient, email: str) -> None:
    """Mot de passe validé → session en attente de 2FA (redirection /auth/2fa)."""
    resp = client.post(
        "/auth/login",
        data={"email": email, "password": "motdepasse123"},
        follow_redirects=False,
    )
    assert resp.status_code in {301, 302}
    assert "/auth/2fa" in resp.headers["Location"]


class TestPendingTwoFADoesNotSurvivePasswordChange:
    """Correction 1 : une session en attente de double authentification ne
    survit pas à un changement de mot de passe — la version de session
    enregistrée quand le mot de passe a été validé est comparée à la version
    actuelle du compte ; si elles diffèrent, l'attente est effacée et la
    personne est renvoyée à la connexion (message neutre), sans session
    ouverte. Les trois voies de changement sont testées."""

    @staticmethod
    def _change_by_person(app: Flask, email: str, secret: str):
        """Voie 1 : le mot de passe est changé par la personne (autre appareil)."""
        c2 = app.test_client()
        _start_pending_2fa(c2, email)
        logged_in = c2.post("/auth/2fa", data={"code": _totp_code(secret)}, follow_redirects=False)
        assert logged_in.status_code in {301, 302}
        return _change_password(c2, "motdepasse123", "changement-perso-456")

    @staticmethod
    def _change_by_link(app: Flask, email: str, monkeypatch):
        """Voie 2 : le mot de passe est changé par un lien de réinitialisation."""

        reset_urls = _capture_reset_urls(app, monkeypatch)
        anon = app.test_client()
        anon.post("/auth/forgot-password", data={"email": email})
        assert len(reset_urls) == 1
        token = reset_urls[0].rsplit("/", 1)[-1]
        chosen = "changement-par-lien-789"
        return anon.post(
            f"/auth/reset-password/{token}",
            data={"new_password": chosen, "new_password_confirm": chosen},
            follow_redirects=False,
        )

    @staticmethod
    def _change_by_bureau(bureau_client: FlaskClient, uid: int):
        """Voie 3 : le bureau réinitialise le compte."""
        return bureau_client.post(f"/auth/reset-password-admin/{uid}", follow_redirects=False)

    @pytest.mark.parametrize("voies", ["personne", "lien", "bureau"])
    def test_pending_2fa_refused_after_password_change(
        self,
        app: Flask,
        voies: str,
        bureau_client: FlaskClient,
        captured_emails,
        monkeypatch,
    ) -> None:
        email = f"2fa-attente-{voies}@test.com"
        _purge_lockout(app, "127.0.0.1", email)
        uid, secret = _create_totp_user(app, email)

        # Mot de passe validé : session en attente portant la version du compte.
        holder = app.test_client()
        _start_pending_2fa(holder, email)
        with holder.session_transaction() as sess:
            assert sess.get("pending_2fa_user_id") == uid
            assert sess.get("pending_2fa_version") is not None

        # Le mot de passe est changé entre-temps (les trois voies).
        if voies == "personne":
            changed = self._change_by_person(app, email, secret)
        elif voies == "lien":
            changed = self._change_by_link(app, email, monkeypatch)
        else:
            changed = self._change_by_bureau(bureau_client, uid)
        assert changed.status_code in {301, 302}

        # La personne qui détenait la session en attente présente son code :
        # refus, retour à la connexion.
        refused = holder.post(
            "/auth/2fa", data={"code": _totp_code(secret)}, follow_redirects=False
        )
        assert refused.status_code in {301, 302}
        assert "/auth/login" in refused.headers["Location"]

        # Message neutre sur la page de connexion.
        page = holder.get("/auth/login")
        assert "Session expirée" in html.unescape(page.data.decode())

        # Pas de session ouverte : page protégée → connexion ; attente effacée.
        blocked = holder.get("/", follow_redirects=False)
        assert blocked.status_code in {301, 302}
        assert "/auth/login" in blocked.headers["Location"]
        with holder.session_transaction() as sess:
            assert sess.get("pending_2fa_user_id") is None
            assert sess.get("pending_2fa_version") is None

    def test_valid_code_still_opens_the_session(self, app: Flask) -> None:
        """Contrôle : sans changement de mot de passe, le code ouvre la session."""
        email = "2fa-valide@test.com"
        _purge_lockout(app, "127.0.0.1", email)
        _uid, secret = _create_totp_user(app, email)

        c = app.test_client()
        _start_pending_2fa(c, email)
        ok = c.post("/auth/2fa", data={"code": _totp_code(secret)}, follow_redirects=False)
        assert ok.status_code in {301, 302}
        assert "/auth/login" not in ok.headers["Location"]
        assert c.get("/").status_code == 200
        with c.session_transaction() as sess:
            assert sess.get("pending_2fa_user_id") is None


class TestProductionBootRequiresTaskBaseUrl:
    """Correction 2 : le démarrage en production SANS la variable TASK_BASE_URL
    dans l'environnement (variable absente, et non valeur vide) est refusé —
    sinon la production hérite de la valeur par défaut (http://localhost) et
    les liens d'activation et de réinitialisation pointent vers une adresse
    qui ne fonctionne pas, pendant que le bureau voit un message de succès."""

    def test_production_boot_refused_without_task_base_url(self) -> None:
        import importlib
        import os

        import app.config as config_module

        # Environnement de production complet et valide, HORS TASK_BASE_URL
        # (absente — retirée de l'environnement, pas mise à une valeur vide).
        valid_env = {
            "SECRET_KEY": "cle-de-production-test-" + "r" * 40,
            "WTF_CSRF_SECRET_KEY": "cle-csrf-de-production-test-" + "s" * 40,
            "ENCRYPTION_KEYS": "A" * 43 + "=",
            "DATABASE_URL": "postgresql://user:pass@db:5432/portal",
            "REDIS_URL": "redis://:pw@redis:6379/0",
            "ADMIN_PASSWORD": "mot-de-passe-admin-test",
        }
        keys = (*valid_env, "TASK_BASE_URL")
        saved = {k: os.environ.get(k) for k in keys}
        try:
            os.environ.update(valid_env)
            os.environ.pop("TASK_BASE_URL", None)

            reloaded = importlib.reload(config_module)
            # Variable absente : la classe hérite de la valeur par défaut.
            assert reloaded.ProductionConfig.TASK_BASE_URL == "http://localhost"
            # Le gate de démarrage (create_app appelle _validate en production)
            # refuse.
            with pytest.raises(RuntimeError, match="TASK_BASE_URL"):
                reloaded.ProductionConfig._validate()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            # Classes reconstruites depuis l'environnement réel (module partagé).
            importlib.reload(config_module)

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "   ",
            "http://localhost",
            "https://localhost:443",
            "http://localhost.",
            "http://app.localhost",
            "LOCALHOST",
            "http://127.0.0.1",
            "http://127.1",
            "http://2130706433",
            "http://0x7f000001",
            "http://0",
            "http://[::1]",
            "http://[0:0:0:0:0:0:0:1]",
            "http://[::ffff:127.0.0.1]",
            "http://0.0.0.0",
            "http://%6cocalhost",
            "http://localhost%2e",
            "http://user@127.0.0.1",
            "https://admin:secret@portail.example.org",
            "http://localhost\\@portail.example.org",
            "portail.example.org",
            "https://",
            "ftp://portail.example.org",
            "javascript:alert(1)",
            "https://portail.example.org:abc",
            "https://portail.example.org:0",
            "http://loc alhost",
            "http://loc\x00alhost",
            "http://loc\u200balhost",
            "http://loc\u2060alhost",
            "portail",
            "portail..example.org",
            "-portail.example.org",
            "http://0x7f.0.0.1",
            "https://portail.example.org/a b",
            "https://portail.example.org/\u202f",
            "https://portail.example.org/\u2060",
            "https://portail.example.org/\u00e9",
            # Contrôles jusque-là sans test (correction 3) — chaque valeur est
            # refusée pour la raison indiquée, vérifié en retirant le contrôle
            # correspondant (voir rapport).
            "https://portail.example.org/%2e",  # % dans le chemin
            "https://portail.example.org/\x01",  # caractère de contrôle ≠ NUL
            "http://169.254.1.1",  # adresse link-local
            "http://[fe80::1]",  # adresse link-local (IPv6)
            "http://224.0.0.1",  # adresse multicast
            "http://[ff02::1]",  # adresse multicast (IPv6)
            "http://240.0.0.1",  # adresse réservée
            "http://por_tail.example.org",  # jeu de caractères du nom : tiret bas
            "http://por|tail.example.org",  # jeu de caractères du nom : pipe
            "http://portail-.example.org",  # étiquette finissant par un tiret
            "http://portail.-example.org",  # étiquette commençant par un tiret
            "https://portail",  # nom sans point
            # Point final sur une adresse IP : 127.0.0.1. est la boucle locale.
            "http://127.0.0.1.",
            # Refusées par la règle du nom ENTIER lisible comme un nombre hexadécimal.
            "http://1.2",
            "http://12.34",
        ],
    )
    def test_production_refuses_any_value_outside_the_accepted_shape(
        self, value: str, monkeypatch
    ) -> None:
        """La forme acceptée est définie une fois (chaîne non vide après
        retrait des espaces aux extrémités ; ni barre oblique inverse, ni %, ni
        espace intérieur, ni caractère non ASCII imprimable (32-126) ; schéma
        http(s) ; aucun identifiant ; port entier 1-65535 ; point final d'un nom
        qualifié retiré avant les vérifications de forme ; hôte
        localhost*/boucle/non routable exclu ; nom aux caractères contraints et
        nom ENTIER non lisible comme un nombre hexadécimal). Tout le reste est
        refusé — sans énumération de cas — avec le même message RuntimeError."""
        from app.config import ProductionConfig

        for key, val in {
            "SECRET_KEY": "cle-de-production-test-" + "r" * 40,
            "WTF_CSRF_SECRET_KEY": "cle-csrf-de-production-test-" + "s" * 40,
            "ENCRYPTION_KEYS": ["A" * 43 + "="],
            "SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@db:5432/portal",
            "RATELIMIT_STORAGE_URI": "redis://:un-mot-de-passe-long@redis:6379/0",
            "ADMIN_PASSWORD": "",
        }.items():
            monkeypatch.setattr(ProductionConfig, key, val, raising=False)
        monkeypatch.setattr(ProductionConfig, "TASK_BASE_URL", value, raising=False)
        with pytest.raises(RuntimeError, match="TASK_BASE_URL"):
            ProductionConfig._validate()

    @pytest.mark.parametrize(
        "value",
        [
            "https://portail.example.org",
            "https://portail.example.org/",
            "https://portail.example.org/portail",
            "https://portail.example.org:8443",
            "  https://portail.example.org  ",
            "https://portail.deslumieresdanslesyeux.fr",
            "http://192.168.1.10",
            "https://[2001:db8::1]",
            "https://[2001:db8::1]:8443",
            # Adresses publiques légitimes refusées à tort par l'ancien contrôle
            # (étiquette lisible comme un nombre hexadécimal, point final) :
            "https://portail.example.de",
            "https://monasso.be",
            "https://monasso.ca",
            "https://www.163.com",
            "https://cafe.example.org",
            "https://2026.portail.example.org",
            "https://portail.example.org.",
            # Nom valide (l'étiquette « 1e3 » est hexadécimale mais le nom
            # ENTIER ne l'est pas) — formé avec son schéma, la forme nue sans
            # schéma étant refusée comme « portail.example.org » ci-dessus.
            "https://1e3.example.org",
            # Relecture 2026-12-06 : préfiltre « au moins un chiffre » de la
            # règle du nom ENTIER lisible en hexadécimal — « dead » est fait de
            # lettres hexadécimales, mais sans chiffre le nom n'est pas un
            # nombre ; retirer le préfiltre le ferait refuser.
            "https://dead.be",
            # Relecture 2026-12-06 : ramenage ::ffff — accepter une IPv4
            # publique écrite en IPv6 ; sans le ramenage, is_reserved la refuse.
            "https://[::ffff:93.184.216.34]",
        ],
    )
    def test_production_accepts_any_value_with_the_accepted_shape(
        self, value: str, monkeypatch
    ) -> None:
        """Toute valeur de la forme acceptée passe, et la valeur retenue est la
        valeur nettoyée de ses espaces aux extrémités."""
        from app.config import ProductionConfig

        for key, val in {
            "SECRET_KEY": "cle-de-production-test-" + "r" * 40,
            "WTF_CSRF_SECRET_KEY": "cle-csrf-de-production-test-" + "s" * 40,
            "ENCRYPTION_KEYS": ["A" * 43 + "="],
            "SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@db:5432/portal",
            "RATELIMIT_STORAGE_URI": "redis://:un-mot-de-passe-long@redis:6379/0",
            "ADMIN_PASSWORD": "",
        }.items():
            monkeypatch.setattr(ProductionConfig, key, val, raising=False)
        monkeypatch.setattr(ProductionConfig, "TASK_BASE_URL", value, raising=False)
        ProductionConfig._validate()
        assert ProductionConfig.TASK_BASE_URL == value.strip()

    def test_stored_value_keeps_its_trailing_dot(self, monkeypatch) -> None:
        """La valeur enregistrée est nettoyée de ses espaces mais CONSERVE le
        point final du nom (retrait fait uniquement pour les vérifications de
        forme, pas sur la valeur stockée)."""
        from app.config import ProductionConfig

        for key, val in {
            "SECRET_KEY": "cle-de-production-test-" + "r" * 40,
            "WTF_CSRF_SECRET_KEY": "cle-csrf-de-production-test-" + "s" * 40,
            "ENCRYPTION_KEYS": ["A" * 43 + "="],
            "SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@db:5432/portal",
            "RATELIMIT_STORAGE_URI": "redis://:un-mot-de-passe-long@redis:6379/0",
            "ADMIN_PASSWORD": "",
        }.items():
            monkeypatch.setattr(ProductionConfig, key, val, raising=False)
        monkeypatch.setattr(
            ProductionConfig, "TASK_BASE_URL", "  https://portail.example.org.  ", raising=False
        )
        ProductionConfig._validate()
        assert ProductionConfig.TASK_BASE_URL == "https://portail.example.org."


class TestPortalUrlTrimmed:
    """Les espaces autour de TASK_BASE_URL ne doivent pas finir dans le lien."""

    def test_spaces_around_base_are_removed(self, app: Flask) -> None:
        from app.tasks.utils import portal_url

        previous = app.config["TASK_BASE_URL"]
        try:
            with app.test_request_context():
                app.config["TASK_BASE_URL"] = f"  {previous}  "
                url = portal_url("auth.login")
        finally:
            app.config["TASK_BASE_URL"] = previous
        assert url == f"{previous.rstrip('/')}/auth/login"

    def test_missing_base_returns_none(self, app: Flask) -> None:
        from app.tasks.utils import portal_url

        previous = app.config["TASK_BASE_URL"]
        try:
            with app.test_request_context():
                app.config["TASK_BASE_URL"] = "   "
                assert portal_url("auth.login") is None
        finally:
            app.config["TASK_BASE_URL"] = previous


class TestResetTokenTypeChecked:
    """Correction 3 : un jeton signé dont le contenu n'est pas un identifiant
    entier strictement positif (chaîne, dictionnaire, entier négatif, booléen)
    est refusé proprement — pas d'erreur 500 remontant jusqu'à la base."""

    @pytest.mark.parametrize(
        "payload",
        [
            ["pas-un-id", "partie-aleatoire"],  # chaîne à la place de l'identifiant
            {"id": 1},  # dictionnaire
            "chaine-brute",  # chaîne nue (format antérieur à la part aléatoire)
            [-5, "partie-aleatoire"],  # entier négatif
            [0, "partie-aleatoire"],  # zéro
            [True, "partie-aleatoire"],  # booléen (pas un identifiant entier)
        ],
    )
    def test_reset_token_with_non_integer_content_is_refused(
        self, app: Flask, client: FlaskClient, monkeypatch, payload
    ) -> None:
        from itsdangerous import URLSafeTimedSerializer

        # Sans propagation d'exception : le gestionnaire d'erreur 500 s'exécute
        # (et annule la session) — l'assertion porte sur la réponse, pas sur une
        # exception levée dans le test.
        monkeypatch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)

        serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])
        token = serializer.dumps(payload, salt="password-reset")
        resp = client.get(f"/auth/reset-password/{token}", follow_redirects=True)
        assert resp.status_code == 200  # surtout pas 500
        assert "invalide ou expiré" in html.unescape(resp.data.decode())


class TestMembersCsvEmailValidation:
    """Correction 4 : une ligne dont l'adresse est mal formée est rejetée avec
    un message citant la ligne et l'adresse ; aucun compte n'est créé. Les
    lignes valides du même fichier sont importées, et le message dit combien
    de comptes ont été créés."""

    def test_import_csv_rejects_malformed_email_and_imports_valid_rows(
        self, app: Flask, bureau_client: FlaskClient, captured_emails
    ) -> None:
        csv_bytes = (
            b"first_name,last_name,email,phone,address,gender,role\n"
            b"Jean,Lefevre,pas-de-arrobas,,,,,member\n"
            b"Marie,Moreau,marie-import@test.com,,,,,member\n"
        )
        resp = bureau_client.post(
            "/members/import",
            data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        body = html.unescape(resp.data.decode())

        # Ligne mal formée rejetée : message citant la ligne et l'adresse.
        assert "Ligne 2" in body
        assert "pas-de-arrobas" in body
        # Aucun compte créé pour la ligne mal formée.
        assert _user_snapshot(app, "pas-de-arrobas") == {}

        # Ligne valide importée : compte + e-mail d'activation ; le message dit
        # combien de comptes ont été créés.
        assert "1 membre(s) importé(s)" in body
        assert len(captured_emails) == 1
        assert captured_emails[0][0] == "marie-import@test.com"
        assert _user_snapshot(app, "marie-import@test.com") != {}
