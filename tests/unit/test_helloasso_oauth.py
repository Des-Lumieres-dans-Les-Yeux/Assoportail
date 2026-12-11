"""Unit tests — fondation OAuth2 HelloAsso (spec 2026-12-09-helloasso-integration §5 P1).

httpx est mocké À LA FRONTIÈRE HTTP (même pattern que ``tests/unit/test_social_linkedin.py``) :
``httpx.post`` (endpoint de token) et ``httpx.Client`` (API orders) — **aucun appel réseau**.
Redis est l'infra de test réelle (127.0.0.1:56380) : préfixe de clé dédié ``helloasso:``
+ purge avant/après chaque test (fixture autouse ``clean_token_cache``).

Contrat : specs/2026-12-09-helloasso-integration.md §5 P1 (items 1 à 4) et
micro-décisions MD-1 à MD-5. Credentials : fakes uniquement.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from flask import Flask
from sqlalchemy import func

from app.extensions import db as _db
from app.models.member import Membership, MembershipSource
from app.services.helloasso import (
    HelloAssoClient,
    _get_access_token,
    sync_helloasso_memberships,
)

# ---------------------------------------------------------------------------
# Constantes — credentials factices (jamais réels)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN_V1 = "jeton-acces-TEST-v1"
ACCESS_TOKEN_V2 = "jeton-acces-TEST-v2"
REFRESH_TOKEN_V1 = "jeton-refresh-TEST-v1"
REFRESH_TOKEN_V2 = "jeton-refresh-TEST-v2"

PROD_TOKEN_URL = "https://api.helloasso.com/oauth2/token"
SANDBOX_TOKEN_URL = "https://api.helloasso-sandbox.com/oauth2/token"
PROD_ORDERS_URL = f"https://api.helloasso.com/v5/organizations/{ORG_SLUG}/orders"

TOKEN_CACHE_KEY = "helloasso:access_token"
# MD-2 : TTL de cache ~25 min — strictement inférieur à l'expiration du token
# (30 min, ``expires_in`` 1800 s, spec §3) : le cache expire toujours avant le token.
TOKEN_CACHE_TTL_MAX = 25 * 60

ORDERS_PAGE = {
    "data": [
        {
            "id": 9001,
            "date": "2026-12-01T10:00:00+00:00",
            "payer": {"email": "membre@exemple.fr", "firstName": "Marie", "lastName": "Patient"},
            "items": [
                {"id": 501, "amount": 2000, "state": "Processed", "type": "Membership"},
            ],
        }
    ],
    "pagination": {"totalPages": 1},
}


# ---------------------------------------------------------------------------
# Stubs httpx — frontière token (POST) et frontière API orders (Client)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class HelloAssoTokenStub:
    """Réponses servies par le faux ``httpx.post`` (endpoint de token).

    Attributes:
        calls: journal (méthode, url) de chaque appel sortant.
        grants: corps ``data`` de chaque POST token (grant_type, client_id…).
        cc_status: statut HTTP répondu à ``grant_type=client_credentials``.
        refresh_status: statut HTTP répondu à ``grant_type=refresh_token``.
        access_token: access_token renvoyé en cas de succès.
        refresh_token: refresh_token renvoyé en cas de succès (rotation).
        send_refresh_token: True → le refresh_token est inclus dans la réponse.
    """

    calls: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    grants: list[dict] = dataclasses.field(default_factory=list)
    cc_status: int = 200
    refresh_status: int = 200
    access_token: str = ACCESS_TOKEN_V1
    refresh_token: str = REFRESH_TOKEN_V1
    send_refresh_token: bool = True


@pytest.fixture
def helloasso_token_api(monkeypatch: pytest.MonkeyPatch) -> HelloAssoTokenStub:
    """Mocker ``httpx.post`` à la frontière de l'endpoint de token HelloAsso."""
    stub = HelloAssoTokenStub()

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        stub.calls.append(("POST", url))
        body = dict(kwargs.get("data") or {})
        stub.grants.append(body)
        request = httpx.Request("POST", url)
        grant = body.get("grant_type")
        status = {
            "client_credentials": stub.cc_status,
            "refresh_token": stub.refresh_status,
        }.get(grant)
        if status is None:
            raise AssertionError(f"grant_type inattendu : {grant!r}")
        if status >= 400:
            return httpx.Response(status, json={"error": "invalid_grant"}, request=request)
        payload: dict[str, object] = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": stub.access_token,
        }
        if stub.send_refresh_token:
            payload["refresh_token"] = stub.refresh_token
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx, "post", fake_post)
    return stub


@dataclasses.dataclass
class HelloAssoOrdersStub:
    """Appels captés par le faux ``httpx.Client`` (API orders)."""

    calls: list[dict] = dataclasses.field(default_factory=list)


@pytest.fixture
def helloasso_orders_api(monkeypatch: pytest.MonkeyPatch) -> HelloAssoOrdersStub:
    """Mocker ``httpx.Client`` à la frontière de l'API orders (page figée)."""
    stub = HelloAssoOrdersStub()

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def get(
            self, url: str, headers: dict | None = None, params: dict | None = None
        ) -> httpx.Response:
            stub.calls.append({"url": url, "headers": headers, "params": params})
            return httpx.Response(200, json=ORDERS_PAGE, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return stub


# ---------------------------------------------------------------------------
# Helpers — cache Redis et table helloasso_credentials
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clean_token_cache(app: Flask) -> Iterator[None]:
    """Purger les clés ``helloasso:*`` avant et après chaque test."""
    _purge_token_cache(app)
    yield
    _purge_token_cache(app)


def _purge_token_cache(app: Flask) -> None:
    """Supprimer toutes les clés du préfixe dédié au cache de token."""
    import redis

    r = redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
    for key in r.scan_iter(match="helloasso:*"):
        r.delete(key)


def _make_client(base_url: str | None = None) -> HelloAssoClient:
    """Client HelloAsso avec les credentials de test."""
    return HelloAssoClient(CLIENT_ID, CLIENT_SECRET, ORG_SLUG, base_url=base_url)


def _seed_refresh_token(app: Flask, token: str, expires_at: datetime) -> None:
    """Insérer une ligne ``helloasso_credentials`` chiffrée (MultiFernet, clé de test).

    Chiffrement construit indépendamment du service (contrat de format :
    MultiFernet sur ``ENCRYPTION_KEYS``, pattern ``google_app_credentials``).
    """
    from cryptography.fernet import Fernet, MultiFernet

    from app.models.helloasso import HelloAssoCredentials

    keys = app.config["ENCRYPTION_KEYS"]
    encrypted = MultiFernet([Fernet(k.encode()) for k in keys]).encrypt(token.encode()).decode()
    with app.app_context():
        _db.session.add(
            HelloAssoCredentials(
                id=1,
                refresh_token_encrypted=encrypted,
                refresh_expires_at=expires_at,
                updated_at=datetime.now(UTC),
            )
        )
        _db.session.commit()


def _stored_refresh_token(app: Flask) -> str | None:
    """Refresh_token déchiffré de la ligne unique (None si absente / illisible)."""
    from cryptography.fernet import Fernet, InvalidToken, MultiFernet

    from app.models.helloasso import HelloAssoCredentials

    with app.app_context():
        row = _db.session.get(HelloAssoCredentials, 1)
        if row is None:
            return None
        keys = app.config["ENCRYPTION_KEYS"]
        try:
            return (
                MultiFernet([Fernet(k.encode()) for k in keys])
                .decrypt(row.refresh_token_encrypted.encode())
                .decode()
            )
        except InvalidToken:
            return "<illisible>"


def _raw_refresh_column(app: Flask) -> str:
    """Valeur BRUTE de la colonne (pour vérifier qu'elle n'est pas en clair)."""
    from app.models.helloasso import HelloAssoCredentials

    with app.app_context():
        row = _db.session.get(HelloAssoCredentials, 1)
        assert row is not None
        return row.refresh_token_encrypted


def _credentials_row_count(app: Flask) -> int:
    """Nombre de lignes ``helloasso_credentials`` (table à ligne unique)."""
    from app.models.helloasso import HelloAssoCredentials

    with app.app_context():
        return _db.session.execute(
            _db.select(func.count()).select_from(HelloAssoCredentials)
        ).scalar_one()


# ---------------------------------------------------------------------------
# MD-1 — endpoint de token dérivé de HELLOASSO_BASE_URL
# ---------------------------------------------------------------------------


class TestTokenUrlDerivation:
    """Schéma + hôte du BASE_URL + ``/oauth2/token`` (spec §3 : prod et sandbox)."""

    def test_prod_base_url_yields_prod_token_endpoint(self) -> None:
        """Défaut prod → https://api.helloasso.com/oauth2/token."""
        assert _make_client().token_url == PROD_TOKEN_URL

    def test_sandbox_base_url_yields_sandbox_token_endpoint(self) -> None:
        """BASE_URL sandbox → https://api.helloasso-sandbox.com/oauth2/token."""
        client = _make_client(base_url="https://api.helloasso-sandbox.com/v5")
        assert client.token_url == SANDBOX_TOKEN_URL


# ---------------------------------------------------------------------------
# P1.3 — échange client_credentials
# ---------------------------------------------------------------------------


class TestClientCredentialsExchange:
    """Exchange client_credentials : endpoint dérivé, corps form, pas de refresh au 1er appel."""

    def test_exchange_posts_client_credentials_to_token_endpoint(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """1er appel sans refresh stocké → POST client_credentials (id + secret), token renvoyé."""
        with app.app_context():
            token = _get_access_token(_make_client())

        assert token == ACCESS_TOKEN_V1
        assert helloasso_token_api.calls == [("POST", PROD_TOKEN_URL)]
        # Aucun refresh tenté (aucun refresh_token stocké) : seul le grant client_credentials.
        assert [g["grant_type"] for g in helloasso_token_api.grants] == ["client_credentials"]
        grant = helloasso_token_api.grants[0]
        assert grant["client_id"] == CLIENT_ID
        assert grant["client_secret"] == CLIENT_SECRET


# ---------------------------------------------------------------------------
# MD-2 — cache Redis de l'access_token
# ---------------------------------------------------------------------------


class TestTokenCache:
    """Clé dédiée, TTL < expiration du token, pas de second échange en cache."""

    def test_second_call_served_from_cache_without_new_exchange(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """Deux appels affilés → un seul POST vers l'endpoint de token (rate-limité)."""
        with app.app_context():
            first = _get_access_token(_make_client())
            second = _get_access_token(_make_client())

        assert first == second == ACCESS_TOKEN_V1
        assert len(helloasso_token_api.calls) == 1

    def test_cached_key_and_ttl_below_token_expiry(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """Le token est caché sous la clé dédiée avec un TTL ~25 min (< 30 min d'expiration)."""
        import redis

        with app.app_context():
            _get_access_token(_make_client())

        r = redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
        assert r.get(TOKEN_CACHE_KEY) == ACCESS_TOKEN_V1.encode()
        ttl = r.ttl(TOKEN_CACHE_KEY)
        # « Refresh avant expiration » : le cache doit expirer avant le token (1800 s).
        assert 0 < ttl <= TOKEN_CACHE_TTL_MAX


# ---------------------------------------------------------------------------
# MD-3 — refresh_token rotatif persisté chiffré + repli
# ---------------------------------------------------------------------------


class TestRefreshRotation:
    """Refresh via le token stocké ; le nouveau refresh_token (rotatif) est persisté chiffré."""

    def test_refresh_uses_stored_token_and_persists_new_one(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """Cache vide + refresh stocké valide → grant refresh_token, rotation persistée."""
        with app.app_context():
            _get_access_token(_make_client())  # client_credentials → persiste REFRESH_V1

        _purge_token_cache(app)  # simule les 25 min écoulées
        helloasso_token_api.access_token = ACCESS_TOKEN_V2
        helloasso_token_api.refresh_token = REFRESH_TOKEN_V2

        with app.app_context():
            token = _get_access_token(_make_client())

        assert token == ACCESS_TOKEN_V2
        assert [g["grant_type"] for g in helloasso_token_api.grants] == [
            "client_credentials",
            "refresh_token",
        ]
        # Le refresh utilise bien le token stocké (pas de ré-auth credentials).
        assert helloasso_token_api.grants[1]["refresh_token"] == REFRESH_TOKEN_V1
        # Rotation : le NOUVEAU refresh_token est persisté, ligne unique, valeur chiffrée.
        assert _stored_refresh_token(app) == REFRESH_TOKEN_V2
        assert _credentials_row_count(app) == 1
        assert REFRESH_TOKEN_V2 not in _raw_refresh_column(app)

    def test_expired_stored_refresh_token_skips_refresh_and_reauthenticates(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """Refresh stocké expiré (TTL dépassée) → client_credentials seul."""
        _seed_refresh_token(app, REFRESH_TOKEN_V1, expires_at=datetime.now(UTC) - timedelta(days=1))

        with app.app_context():
            token = _get_access_token(_make_client())

        assert token == ACCESS_TOKEN_V1
        # Endpoint rate-limité : un refresh voué à l'échec ne doit pas être tenté.
        assert [g["grant_type"] for g in helloasso_token_api.grants] == ["client_credentials"]


class TestRefreshFallback:
    """P1.3 — repli sur client_credentials si le refresh est invalide."""

    def test_invalid_refresh_falls_back_to_client_credentials(
        self, app: Flask, helloasso_token_api: HelloAssoTokenStub
    ) -> None:
        """Refresh refusé (400) → repli client_credentials, nouveau refresh persisté."""
        _seed_refresh_token(app, REFRESH_TOKEN_V1, datetime.now(UTC) + timedelta(days=30))
        helloasso_token_api.refresh_status = 400
        helloasso_token_api.access_token = ACCESS_TOKEN_V2
        helloasso_token_api.refresh_token = REFRESH_TOKEN_V2

        with app.app_context():
            token = _get_access_token(_make_client())

        assert token == ACCESS_TOKEN_V2
        assert [g["grant_type"] for g in helloasso_token_api.grants] == [
            "refresh_token",
            "client_credentials",
        ]
        assert _stored_refresh_token(app) == REFRESH_TOKEN_V2


# ---------------------------------------------------------------------------
# P1.3 — Bearer injecté par requête + sync existante inchangée hors auth
# ---------------------------------------------------------------------------


class TestBearerInjection:
    """Le Bearer OAuth2 (et non un token statique) est injecté par requête."""

    def test_membership_items_request_carries_bearer(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """get_membership_items envoie Authorization: Bearer <access_token> + URL organisation."""
        with app.app_context():
            page = _make_client().get_membership_items()

        assert len(page.data) == 1
        assert len(helloasso_orders_api.calls) == 1
        call = helloasso_orders_api.calls[0]
        assert call["url"] == PROD_ORDERS_URL
        assert call["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN_V1}"
        # Le token a d'abord été obtenu via l'endpoint de token (un seul POST).
        assert len(helloasso_token_api.calls) == 1


class TestSyncEndToEnd:
    """``sync_helloasso_memberships`` : même comportement qu'avant, auth OAuth2 en plus."""

    def test_sync_imports_membership_with_oauth_client(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Sync complète : 1 adhésion importée, Bearer OAuth2, refresh_token persisté."""
        with app.app_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        assert helloasso_orders_api.calls[0]["headers"]["Authorization"] == (
            f"Bearer {ACCESS_TOKEN_V1}"
        )
        with app.app_context():
            membership = _db.session.execute(
                _db.select(Membership).filter_by(helloasso_order_id="9001")
            ).scalar_one()
            assert membership.amount == Decimal("20.00")
            assert membership.source == MembershipSource.HELLOASSO
        # L'échange initial a persisté le refresh_token rotatif (chiffré).
        assert _stored_refresh_token(app) == REFRESH_TOKEN_V1


# ---------------------------------------------------------------------------
# MD-5 — skip propre sans credentials + câblage des flags (P1 items 1-2)
# ---------------------------------------------------------------------------


class TestCleanSkip:
    """Sans credentials : la tâche skippe proprement, aucun appel réseau, l'app démarre."""

    def test_task_skips_without_credentials(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Flags vides → « skipped: credentials missing », zéro appel HTTP."""
        from app.tasks.helloasso_sync import sync_helloasso

        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", "")
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", "")
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", "")

        # .run() : corps de la tâche sans la mécanique ContextTask (qui créerait
        # une seconde app en config « prod ») — exécuté dans le contexte du test.
        with app.app_context():
            result = sync_helloasso.run()

        assert result == "skipped: credentials missing"
        assert helloasso_token_api.calls == []
        assert helloasso_orders_api.calls == []

    def test_config_exposes_helloasso_flags(self, app: Flask) -> None:
        """P1 item 2 : les 4 flags sont câblés dans app.config (pattern os.environ.get)."""
        for key in (
            "HELLOASSO_CLIENT_ID",
            "HELLOASSO_CLIENT_SECRET",
            "HELLOASSO_ORGANIZATION_SLUG",
            "HELLOASSO_BASE_URL",
        ):
            assert key in app.config
