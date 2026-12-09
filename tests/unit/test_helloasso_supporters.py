"""Unit tests — HelloAsso P2b-1 : membres de soutien + réglages portail.

Contrat : specs/2026-12-09-helloasso-p2b-soutiens.md §1 (R1 à R9) et
micro-décisions MD-A à MD-F :
  - R1 : ``HelloAssoItem.name`` optionnel (absent → None, comportement inchangé) ;
  - R2/R5 : soutien → ligne ``helloasso_supporters`` (dédup ``item_id``, MD-E),
    AUCUN User / Membership / email bureau ; actif → chemin P2 inchangé ;
  - R3 : ``helloasso_settings`` ligne unique + classmethod ``.get()`` ;
  - R4 : classification par substring insensible à la casse ; patterns vides /
    illisible → tout actif ; ``name`` None avec patterns → actif + warning ;
  - R6 : le watermark avance aussi sur les imports soutien ;
  - R7 : priorité from_date : paramètre > watermark > settings.start_date >
    env ``HELLOASSO_SYNC_FROM`` > défaut 30 j (MD-3 inchangée) ;
  - R8 : la tâche skippe proprement (0 appel API) si ``sync_enabled=False`` ;
    pas de ligne settings → activée (rétrocompatibilité).

httpx est mocké À LA FRONTIÈRE HTTP (même pattern que
``tests/unit/test_helloasso_sync_p2.py``) — **aucun appel réseau**.
Credentials : fakes uniquement.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from flask import Flask
from sqlalchemy import func

from app.extensions import db as _db
from app.models.helloasso import HelloAssoSettings, HelloAssoSupporter, HelloAssoSyncState
from app.models.member import Membership
from app.models.user import User
from app.services.helloasso import sync_helloasso_memberships

# ---------------------------------------------------------------------------
# Constantes — credentials factices (jamais réels)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN = "jeton-acces-TEST"

ORDER_DATE = "2026-12-01T10:00:00+00:00"
ORDER_DAY = date(2026, 12, 1)
EXPIRES_AT = date(2027, 12, 1)  # order_date + 365 j (MEMBERSHIP_DURATION_DAYS)

SUPPORTER_NAME = "Membre de soutien 2027"
ACTIVE_NAME = "Adhésion 2027"

SUPPORTER_USER = {"email": "Soutien@exemple.fr", "firstName": "Sam", "lastName": "Soutin"}


# ---------------------------------------------------------------------------
# Pages de commandes HelloAsso (fixtures de réponse API)
# ---------------------------------------------------------------------------


def _item(
    item_id: int = 501,
    amount: int = 1000,
    name: str | None = None,
    user: dict | None = None,
) -> dict:
    """Un item Membership/Processed — ``name`` absent si None (défensif R1)."""
    item: dict = {"id": item_id, "amount": amount, "state": "Processed", "type": "Membership"}
    if name is not None:
        item["name"] = name
    if user is not None:
        item["user"] = user
    return item


def _orders_page(*items: dict, order_id: int = 9001, order_date: str = ORDER_DATE) -> dict:
    """Une commande portant les items donnés ; payeur inconnu du portail."""
    return {
        "data": [
            {
                "id": order_id,
                "date": order_date,
                "payer": {"email": "payeur@exemple.fr", "firstName": "Paul", "lastName": "Payeur"},
                "items": list(items),
            }
        ],
        "pagination": {"totalPages": 1},
    }


# ---------------------------------------------------------------------------
# Stubs httpx — frontière token (POST) et frontière API orders (Client)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class HelloAssoTokenStub:
    """Appels captés par le faux ``httpx.post`` (endpoint de token)."""

    calls: list[str] = dataclasses.field(default_factory=list)


@pytest.fixture
def helloasso_token_api(monkeypatch: pytest.MonkeyPatch) -> HelloAssoTokenStub:
    """Mocker ``httpx.post`` (endpoint de token) : client_credentials réussi."""
    stub = HelloAssoTokenStub()

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        stub.calls.append(url)
        payload = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": ACCESS_TOKEN,
            "refresh_token": "jeton-refresh-TEST",
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return stub


@dataclasses.dataclass
class HelloAssoOrdersStub:
    """Appels captés par le faux ``httpx.Client`` (API orders) + page servie."""

    calls: list[dict] = dataclasses.field(default_factory=list)
    page: dict = dataclasses.field(default_factory=lambda: _orders_page(_item(name=ACTIVE_NAME)))


@pytest.fixture
def helloasso_orders_api(monkeypatch: pytest.MonkeyPatch) -> HelloAssoOrdersStub:
    """Mocker ``httpx.Client`` à la frontière de l'API orders (page configurable)."""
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
            return httpx.Response(200, json=stub.page, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return stub


@pytest.fixture(autouse=True)
def clean_token_cache(app: Flask) -> Iterator[None]:
    """Purger les clés ``helloasso:*`` avant et après chaque test (isolation Redis)."""
    _purge_token_cache(app)
    yield
    _purge_token_cache(app)


def _purge_token_cache(app: Flask) -> None:
    """Supprimer toutes les clés du préfixe dédié au cache de token."""
    import redis

    r = redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
    for key in r.scan_iter(match="helloasso:*"):
        r.delete(key)


# ---------------------------------------------------------------------------
# Helpers — mailer, tables helloasso, synchro
# ---------------------------------------------------------------------------


@pytest.fixture
def mail_captures(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Capturer ``_deliver(to_email, subject, body)`` — aucun envoi réel."""
    import app.services.mailer as mailer

    captures: list[tuple[str, str, str]] = []

    def fake_deliver(to_email: str, subject: str, body: str) -> None:
        captures.append((to_email, subject, body))

    monkeypatch.setattr(mailer, "_deliver", fake_deliver)
    return captures


def _seed_settings(app: Flask, **fields: object) -> None:
    """Insérer la ligne unique ``helloasso_settings`` (id=1)."""
    with app.app_context():
        _db.session.add(HelloAssoSettings(id=1, **fields))
        _db.session.commit()


def _seed_sync_state(app: Flask, last_order_date: date | None) -> None:
    """Insérer la ligne unique ``helloasso_sync_state`` (watermark)."""
    with app.app_context():
        _db.session.add(HelloAssoSyncState(id=1, last_order_date=last_order_date))
        _db.session.commit()


def _sync_state_row(app: Flask) -> tuple[date | None, datetime | None]:
    """(last_order_date, updated_at) de la ligne unique — (None, None) si absente."""
    with app.app_context():
        row = _db.session.get(HelloAssoSyncState, 1)
        if row is None:
            return None, None
        return row.last_order_date, row.updated_at


def _supporters(app: Flask) -> list[HelloAssoSupporter]:
    """Toutes les lignes ``helloasso_supporters``."""
    with app.app_context():
        return list(_db.session.scalars(_db.select(HelloAssoSupporter)))


def _count(app: Flask, model: type) -> int:
    """Nombre de lignes d'un modèle."""
    with app.app_context():
        stmt = _db.select(func.count()).select_from(model)
        return _db.session.execute(stmt).scalar_one()


def _query_user(app: Flask, email: str) -> User | None:
    """Relire un utilisateur depuis la base (hors session de test)."""
    with app.app_context():
        return _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one_or_none()


def _run_sync(app: Flask) -> int:
    """Exécuter la synchro avec les credentials de test (contexte de requête)."""
    with app.test_request_context():
        return sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)


# ---------------------------------------------------------------------------
# R4 — classification actif / soutien
# ---------------------------------------------------------------------------


class TestClassification:
    """Substring insensible à la casse ; défauts sûrs → tout actif."""

    def test_case_insensitive_substring_routes_to_supporter(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Pattern « Soutien » (majuscules) capture « membre de soutien 2027 »."""
        _seed_settings(app, supporter_patterns='["Soutien"]')
        helloasso_orders_api.page = _orders_page(_item(name="membre de soutien 2027"))

        created = _run_sync(app)

        assert created == 0  # 0 Membership (R5 : le soutien n'en crée pas)
        assert _count(app, Membership) == 0
        assert _count(app, User) == 0
        supporters = _supporters(app)
        assert len(supporters) == 1
        assert supporters[0].helloasso_item_id == 501

    def test_non_matching_name_stays_active(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Nom sans pattern → chemin ACTIF P2 (Membership + compte en attente)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(_item(name=ACTIVE_NAME))

        created = _run_sync(app)

        assert created == 1
        assert _count(app, Membership) == 1
        assert _count(app, HelloAssoSupporter) == 0
        assert _query_user(app, "payeur@exemple.fr") is not None

    def test_empty_patterns_keep_p2_behaviour(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Patterns « [] » (défaut) → tout ACTIF, même avec « soutien » dans le nom."""
        _seed_settings(app, supporter_patterns="[]")
        helloasso_orders_api.page = _orders_page(_item(name=SUPPORTER_NAME))

        created = _run_sync(app)

        assert created == 1
        assert _count(app, Membership) == 1
        assert _count(app, HelloAssoSupporter) == 0

    def test_unreadable_patterns_warn_and_keep_all_active(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """JSON illisible → warning loggé + tout ACTIF (aucun crash)."""
        _seed_settings(app, supporter_patterns="pas-du-json{")
        helloasso_orders_api.page = _orders_page(_item(name=SUPPORTER_NAME))

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1
        assert _count(app, Membership) == 1
        assert _count(app, HelloAssoSupporter) == 0
        assert any(
            record.levelno >= logging.WARNING and "supporter_patterns" in record.getMessage()
            for record in caplog.records
        )

    def test_missing_name_with_patterns_warns_and_stays_active(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """R1/R4 : item sans ``name`` + patterns configurés → ACTIF + warning."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(_item())  # pas de champ name

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1
        assert _count(app, Membership) == 1
        assert _count(app, HelloAssoSupporter) == 0
        assert any(
            record.levelno >= logging.WARNING and "sans nom" in record.getMessage()
            for record in caplog.records
        )


# ---------------------------------------------------------------------------
# R2/R5 — import des soutiens (sans compte) + dédup + commande mixte
# ---------------------------------------------------------------------------


class TestSupporterImport:
    """Soutien → ligne dédiée, zéro User/Membership/email ; actif inchangé."""

    def test_supporter_imported_without_account(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Ligne créée (bénéficiaire item.user, expires = commande + 365 j), aucun compte."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(
            _item(name=SUPPORTER_NAME, amount=1000, user=SUPPORTER_USER)
        )

        created = _run_sync(app)

        assert created == 0
        (supporter,) = _supporters(app)
        assert supporter.helloasso_item_id == 501
        assert supporter.helloasso_order_id == "9001"
        assert supporter.first_name == "Sam"
        assert supporter.last_name == "Soutin"
        assert supporter.email == "soutien@exemple.fr"  # lower() comme le chemin actif
        assert supporter.amount == Decimal("10.00")
        assert supporter.order_date == ORDER_DAY
        assert supporter.started_at == ORDER_DAY
        assert supporter.expires_at == EXPIRES_AT
        assert supporter.created_at is not None
        # R5 : AUCUN compte, AUCUNE adhésion, AUCUN email bureau.
        assert _query_user(app, "soutien@exemple.fr") is None
        assert _count(app, User) == 0
        assert _count(app, Membership) == 0
        assert mail_captures == []

    def test_supporter_without_item_user_falls_back_to_payer(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Bénéficiaire = payer quand ``item.user`` est absent (même règle que l'actif)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(_item(name=SUPPORTER_NAME))

        _run_sync(app)

        (supporter,) = _supporters(app)
        assert supporter.email == "payeur@exemple.fr"
        assert supporter.first_name == "Paul"
        assert supporter.last_name == "Payeur"

    def test_dedup_by_item_id_skips_second_import(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """MD-E : second run sur le même item → 0 import, watermark inchangé."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(_item(name=SUPPORTER_NAME))

        _run_sync(app)
        after_first = _sync_state_row(app)
        assert after_first[0] == ORDER_DAY

        created = _run_sync(app)

        assert created == 0
        assert _count(app, HelloAssoSupporter) == 1
        assert _sync_state_row(app) == after_first

    def test_mixed_order_routes_active_and_supporter(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Commande mixte (MD-E) : actif → compte + email bureau ; soutien → ligne dédiée."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(
            _item(501, 2000, name=ACTIVE_NAME),
            _item(502, 1000, name=SUPPORTER_NAME, user=SUPPORTER_USER),
        )

        created = _run_sync(app)

        assert created == 1  # 1 Membership (le soutien n'en compte pas)
        assert _count(app, Membership) == 1
        assert _count(app, HelloAssoSupporter) == 1
        (supporter,) = _supporters(app)
        assert supporter.helloasso_item_id == 502
        assert supporter.helloasso_order_id == "9001"  # même commande que l'item actif
        # Actif : compte en attente créé pour le payeur + email au bureau.
        active_user = _query_user(app, "payeur@exemple.fr")
        assert active_user is not None
        assert active_user.is_active is False
        assert _query_user(app, "soutien@exemple.fr") is None
        assert len(mail_captures) == 1
        assert mail_captures[0][0] == "bureau@test.com"

    def test_watermark_advances_on_supporter_only_run(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """R6 : run soutien-seul → watermark avancé à la date de commande."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _orders_page(_item(name=SUPPORTER_NAME))

        _run_sync(app)

        last_order_date, updated_at = _sync_state_row(app)
        assert last_order_date == ORDER_DAY
        assert updated_at is not None


# ---------------------------------------------------------------------------
# R8 — activation de la synchro (tâche)
# ---------------------------------------------------------------------------


class TestTaskActivation:
    """``sync_enabled=False`` → skip propre, 0 appel API ; pas de ligne → activé."""

    def test_disabled_settings_skip_with_zero_api_calls(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Synchro désactivée dans les réglages portail → skip, aucun appel HTTP."""
        from app.tasks.helloasso_sync import sync_helloasso

        _seed_settings(app, sync_enabled=False)
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", CLIENT_ID)
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", ORG_SLUG)

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "skipped: sync disabled in portal settings"
        assert helloasso_token_api.calls == []
        assert helloasso_orders_api.calls == []

    def test_no_settings_row_keeps_sync_enabled(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Rétrocompatibilité : aucune ligne settings → la synchro tourne."""
        from app.tasks.helloasso_sync import sync_helloasso

        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", CLIENT_ID)
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", ORG_SLUG)

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "imported 1 new membership(s)"
        assert _count(app, Membership) == 1


# ---------------------------------------------------------------------------
# R7 — priorité from_date : paramètre > watermark > start_date > env > 30 j
# ---------------------------------------------------------------------------


class TestStartDatePriority:
    """Les réglages portail (start_date) priment sur le flag env (décision 2-a)."""

    def test_settings_start_date_beats_env_flag(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``start_date`` settings bate ``HELLOASSO_SYNC_FROM``."""
        _seed_settings(app, start_date=date(2026, 9, 1))
        monkeypatch.setitem(app.config, "HELLOASSO_SYNC_FROM", "2026-11-01")

        _run_sync(app)

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-09-01T00:00:00"

    def test_watermark_beats_settings_start_date(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """MD-3 inchangée : le watermark stocké prime sur la start_date."""
        _seed_sync_state(app, date(2026, 10, 15))
        _seed_settings(app, start_date=date(2026, 9, 1))

        _run_sync(app)

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-10-15T00:00:00"

    def test_explicit_param_beats_settings_start_date(
        self,
        app: Flask,
        helloasso_token_api: HelloAssoTokenStub,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Le paramètre explicite reste premier dans la chaîne de priorité."""
        _seed_settings(app, start_date=date(2026, 9, 1))

        with app.test_request_context():
            sync_helloasso_memberships(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=datetime(2026, 1, 1, tzinfo=UTC)
            )

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-01-01T00:00:00"


# ---------------------------------------------------------------------------
# R3 — modèle réglages (ligne unique + .get())
# ---------------------------------------------------------------------------


class TestSettingsModel:
    """``HelloAssoSettings.get()`` — pattern singleton ``AssociationConfig``."""

    def test_get_auto_creates_defaults(self, app: Flask) -> None:
        """Aucune ligne → auto-créée avec les défauts (True, « [] », None)."""
        with app.app_context():
            row = HelloAssoSettings.get()
            assert row.id == 1
            assert row.sync_enabled is True
            assert row.supporter_patterns == "[]"
            assert row.start_date is None
            assert row.updated_at is not None

    def test_get_returns_existing_row(self, app: Flask) -> None:
        """Ligne existante → renvoyée telle quelle (pas d'écrasement)."""
        _seed_settings(app, sync_enabled=False, supporter_patterns='["soutien"]')

        with app.app_context():
            row = HelloAssoSettings.get()
            assert row.sync_enabled is False
            assert row.supporter_patterns == '["soutien"]'
