"""Unit tests — HelloAsso P2 : synchro planifiée + compte en attente + watermark.

Contrat : specs/2026-12-09-helloasso-integration.md §5 P2 et micro-décisions
MD-1 à MD-5 :
  1. câblage Celery — ``tasks.sync_helloasso`` enregistrée + beat 1800 s ;
  2. membre inconnu → compte ``is_active=False`` + email au(x) membre(s) du
     bureau (« Nouveau membre à qualifier », lien vers sa fiche) ;
  3. watermark anti-backfill — table ligne unique ``helloasso_sync_state``
     (MD-2), priorité ``from_date`` : paramètre > watermark > flag
     ``HELLOASSO_SYNC_FROM`` > défaut 30 jours (MD-3).

httpx est mocké À LA FRONTIÈRE HTTP (même pattern que
``tests/unit/test_helloasso_oauth.py``) — **aucun appel réseau**.
Credentials : fakes uniquement.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from flask import Flask

from app.extensions import db as _db
from app.models.member import Membership, MembershipSource
from app.models.user import User, UserRole
from app.services.helloasso import sync_helloasso_memberships

# ---------------------------------------------------------------------------
# Constantes — credentials factices (jamais réels)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN = "jeton-acces-TEST"

ORDER_DATE = "2026-12-01T10:00:00+00:00"


# ---------------------------------------------------------------------------
# Pages de commandes HelloAsso (fixtures de réponse API)
# ---------------------------------------------------------------------------


def _orders_page(
    order_id: int = 9001,
    order_date: str = ORDER_DATE,
    payer_email: str = "membre@exemple.fr",
    item_id: int = 501,
) -> dict:
    """Une commande Adhésion/Processed, payeur inconnu du portail par défaut."""
    return {
        "data": [
            {
                "id": order_id,
                "date": order_date,
                "payer": {"email": payer_email, "firstName": "Marie", "lastName": "Patient"},
                "items": [
                    {"id": item_id, "amount": 2000, "state": "Processed", "type": "Membership"},
                ],
            }
        ],
        "pagination": {"totalPages": 1},
    }


def _two_orders_page() -> dict:
    """Deux commandes (20/11 puis 05/12) — pour vérifier le MAX du watermark."""
    page = _orders_page(
        order_id=9001, order_date="2026-11-20T08:00:00+00:00", payer_email="a@exemple.fr"
    )
    second = _orders_page(
        order_id=9002,
        order_date="2026-12-05T09:00:00+00:00",
        payer_email="b@exemple.fr",
        # Ids d'item DISTINCTS : uniques côté HelloAsso (dédup item_id, R5).
        item_id=502,
    )
    page["data"].extend(second["data"])
    return page


# ---------------------------------------------------------------------------
# Stubs httpx — frontière token (POST) et frontière API orders (Client)
# ---------------------------------------------------------------------------


@pytest.fixture
def helloasso_token_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mocker ``httpx.post`` (endpoint de token) : client_credentials réussi."""

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        payload = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": ACCESS_TOKEN,
            "refresh_token": "jeton-refresh-TEST",
        }
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx, "post", fake_post)


@dataclasses.dataclass
class HelloAssoOrdersStub:
    """Appels captés par le faux ``httpx.Client`` (API orders) + page servie."""

    calls: list[dict] = dataclasses.field(default_factory=list)
    page: dict = dataclasses.field(default_factory=_orders_page)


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
# Helpers — capture mailer et table helloasso_sync_state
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


def _seed_sync_state(app: Flask, last_order_date: date | None) -> None:
    """Insérer la ligne unique ``helloasso_sync_state`` (watermark)."""
    from app.models.helloasso import HelloAssoSyncState

    with app.app_context():
        _db.session.add(HelloAssoSyncState(id=1, last_order_date=last_order_date))
        _db.session.commit()


def _sync_state_row(app: Flask) -> tuple[date | None, datetime | None]:
    """(last_order_date, updated_at) de la ligne unique — (None, None) si absente."""
    from app.models.helloasso import HelloAssoSyncState

    with app.app_context():
        row = _db.session.get(HelloAssoSyncState, 1)
        if row is None:
            return None, None
        return row.last_order_date, row.updated_at


def _query_user(app: Flask, email: str) -> User | None:
    """Relire un utilisateur depuis la base (hors session de test)."""
    with app.app_context():
        return _db.session.execute(_db.select(User).filter_by(email=email)).scalar_one_or_none()


# ---------------------------------------------------------------------------
# P2 chantier 2 — membre inconnu : compte en attente + email au bureau
# ---------------------------------------------------------------------------


class TestUnknownMember:
    """Un email inconnu du portail → compte INACTIF + notification au bureau."""

    def test_unknown_member_creates_inactive_account_and_emails_bureau(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Compte créé ``is_active=False`` ; un email par membre du bureau."""
        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        user = _query_user(app, "membre@exemple.fr")
        assert user is not None
        # MD-1 : compte en attente — le bureau qualifie (rôle, activation).
        assert user.is_active is False
        assert user.role == UserRole.MEMBER
        assert user.password_hash  # mot de passe aléatoire posé (colonne NOT NULL)
        assert user.must_change_password is True

        assert len(mail_captures) == 1
        to_email, subject, body = mail_captures[0]
        assert to_email == "bureau@test.com"
        assert "Nouveau membre à qualifier" in subject
        assert "Marie Patient" in subject
        assert "membre@exemple.fr" in body
        assert f"/members/{user.id}" in body

    def test_known_member_attached_without_email(
        self,
        app: Flask,
        member_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Email déjà connu → rattachement, AUCUN email bureau, compte inchangé."""
        helloasso_orders_api.page = _orders_page(payer_email="membre@test.com")

        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        with app.app_context():
            membership = _db.session.execute(
                _db.select(Membership).filter_by(helloasso_order_id="9001")
            ).scalar_one()
            assert membership.user_id == member_user.id
            assert membership.amount == Decimal("20.00")
        user = _query_user(app, "membre@test.com")
        assert user is not None
        assert user.is_active is True  # inchangé
        assert mail_captures == []

    def test_zero_bureau_creates_account_with_warning(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Aucun bureau → comptes créés quand même, warning loggé, pas d'exception."""
        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            with app.test_request_context():
                created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        user = _query_user(app, "membre@exemple.fr")
        assert user is not None
        assert user.is_active is False
        assert mail_captures == []
        assert any(
            record.levelno >= logging.WARNING and "bureau" in record.getMessage().lower()
            for record in caplog.records
        )

    def test_email_failure_does_not_block_import(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """MD-4 : un échec d'email ne bloque JAMAIS l'import (log + continue)."""
        import app.services.mailer as mailer

        def boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("smtp indisponible")

        monkeypatch.setattr(mailer, "send_new_member_pending_email", boom)

        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        user = _query_user(app, "membre@exemple.fr")
        assert user is not None
        assert user.is_active is False


# ---------------------------------------------------------------------------
# P2 chantier 3 — watermark anti-backfill (MD-2 / MD-3)
# ---------------------------------------------------------------------------


class TestFromDatePicker:
    """Priorité : paramètre explicite > watermark stocké > flag > défaut 30 j."""

    def test_no_state_no_flag_uses_30_day_default(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Ni watermark ni flag → fenêtre défaut : now − 30 jours."""
        with app.test_request_context():
            sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        sent = helloasso_orders_api.calls[0]["params"]["from"]
        expected = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
        assert sent[:10] == expected

    def test_flag_sets_from_date(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Flag ``HELLOASSO_SYNC_FROM`` (date ISO) → fenêtre à partir de cette date."""
        monkeypatch.setitem(app.config, "HELLOASSO_SYNC_FROM", "2026-11-01")

        with app.test_request_context():
            sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-11-01T00:00:00"

    def test_invalid_flag_warns_and_falls_back_to_default(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Flag illisible → warning loggé + défaut 30 jours."""
        monkeypatch.setitem(app.config, "HELLOASSO_SYNC_FROM", "pas-une-date")

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            with app.test_request_context():
                sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        sent = helloasso_orders_api.calls[0]["params"]["from"]
        expected = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
        assert sent[:10] == expected
        assert any("HELLOASSO_SYNC_FROM" in record.getMessage() for record in caplog.records)

    def test_state_wins_over_flag(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Watermark stocké prioritaire sur le flag (MD-3)."""
        _seed_sync_state(app, date(2026, 10, 15))
        monkeypatch.setitem(app.config, "HELLOASSO_SYNC_FROM", "2026-11-01")

        with app.test_request_context():
            sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-10-15T00:00:00"

    def test_explicit_param_wins_over_state(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Le paramètre explicite l'emporte sur le watermark stocké."""
        _seed_sync_state(app, date(2026, 10, 15))

        with app.test_request_context():
            sync_helloasso_memberships(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=datetime(2026, 1, 1, tzinfo=UTC)
            )

        assert helloasso_orders_api.calls[0]["params"]["from"] == "2026-01-01T00:00:00"


class TestWatermarkPersistence:
    """Le watermark avance à la date de commande MAX importée ; sinon inchangé."""

    def test_after_import_watermark_is_order_date(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Run avec import → ``last_order_date`` = date de commande importée."""
        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 1
        last_order_date, updated_at = _sync_state_row(app)
        assert last_order_date == date(2026, 12, 1)
        assert updated_at is not None

    def test_watermark_is_max_of_imported_orders(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Deux commandes (20/11, 05/12) → watermark = MAX (05/12)."""
        helloasso_orders_api.page = _two_orders_page()

        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 2
        last_order_date, _ = _sync_state_row(app)
        assert last_order_date == date(2026, 12, 5)

    def test_no_import_leaves_watermark_unchanged(
        self,
        app: Flask,
        member_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Item déjà importé (dédup ``helloasso_item_id``, hotfix R5) → 0 import."""
        with app.app_context():
            _db.session.add(
                Membership(
                    user_id=member_user.id,
                    source=MembershipSource.HELLOASSO,
                    amount=Decimal("20.00"),
                    started_at=date(2026, 12, 1),
                    expires_at=date(2027, 12, 1),
                    helloasso_order_id="9001",
                    helloasso_item_id=501,  # item de la page par défaut (_orders_page)
                    is_pending=False,
                )
            )
            _db.session.commit()
        _seed_sync_state(app, date(2026, 10, 15))
        before_date, before_updated = _sync_state_row(app)

        with app.test_request_context():
            created = sync_helloasso_memberships(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

        assert created == 0
        assert _sync_state_row(app) == (before_date, before_updated)


class TestSyncStateModel:
    """MD-2 : table ``helloasso_sync_state`` créée par ``db.create_all``."""

    def test_table_exists_in_schema(self, app: Flask) -> None:
        """La table du watermark fait partie du schéma (create_all, pas alembic)."""
        from sqlalchemy import inspect

        with app.app_context():
            tables = inspect(_db.engine).get_table_names()
        assert "helloasso_sync_state" in tables

    def test_single_row_roundtrip(self, app: Flask) -> None:
        """Ligne unique lisible/relecturable (id, date, updated_at défaut)."""
        from app.models.helloasso import HelloAssoSyncState

        with app.app_context():
            _db.session.add(HelloAssoSyncState(id=1, last_order_date=date(2026, 12, 1)))
            _db.session.commit()
            row = _db.session.get(HelloAssoSyncState, 1)
            assert row.last_order_date == date(2026, 12, 1)
            assert row.updated_at is not None


# ---------------------------------------------------------------------------
# P2 chantier 1 — câblage Celery (include + beat_schedule)
# ---------------------------------------------------------------------------


class TestCeleryWiring:
    """La tâche est enregistrée et planifiée par le beat (1800 s = 30 min)."""

    def test_sync_task_registered_and_beat_scheduled(self) -> None:
        import app.tasks.helloasso_sync  # noqa: F401 — enregistre la tâche sur l'app par défaut
        from app.tasks import celery

        assert "tasks.sync_helloasso" in celery.tasks
        assert "app.tasks.helloasso_sync" in celery.conf.include
        entry = celery.conf.beat_schedule["sync-helloasso-memberships"]
        assert entry["task"] == "tasks.sync_helloasso"
        assert entry["schedule"] == 1800.0
