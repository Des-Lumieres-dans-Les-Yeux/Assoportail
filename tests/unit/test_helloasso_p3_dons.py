"""Tests unitaires — HelloAsso P3 : import simplifié des dons.

Contrat : specs/2026-12-11-helloasso-p3-dons.md —
  - R1 migration 0055 : ``transactions.helloasso_order_id`` (String(100),
    nullable, unique, indexée) ; chaîne 0054→0055 ; downgrade : colonne
    supprimée ;
  - R2 ``TransactionSource.HELLOASSO = "helloasso"`` ; ``_CERFA_SOURCES``
    inchangé → un don importé n'est JAMAIS éligible CERFA ;
  - R3 ``sync_helloasso_donations`` : fetch ``formType=Donation`` (items
    ``Processed`` uniquement), groupement par commande (MD-1 : 1 commande =
    1 Transaction, montant = somme des centimes / 100), création (MD-3/MD-4),
    dédup par ``helloasso_order_id``, savepoint par commande (MD-6),
    watermark ;
  - R4 tâche : adhésions puis dons, résumé combiné, gardes inchangées ;
  - R5 micro-UI trésorerie (MD-8) : dropdown filtre, libellé détail,
    ``source_labels`` de l'export XLSX.

httpx est mocké À LA FRONTIÈRE HTTP (même pattern que
``tests/unit/test_helloasso_sync_p2.py``) — **aucun appel réseau**.
Credentials : fakes uniquement. Migration 0055 vérifiée sur base
PostgreSQL jetable (pattern ``flask db`` de ``test_tombola_helloasso.py``).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import logging
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.extensions import db as _db
from app.models.helloasso import HelloAssoSyncState
from app.models.treasury import Transaction, TransactionSource, TransactionType

# ---------------------------------------------------------------------------
# Constantes — credentials factices (jamais réels)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN = "jeton-acces-TEST"

ORDER_DATE = "2026-12-01T10:00:00+00:00"
FROM_DATE = datetime(2026, 11, 1, tzinfo=UTC)

REPO_ROOT = Path(__file__).resolve().parents[2]
# Suffixe unique par run : d'autres sessions/lots peuvent partager le même
# serveur PostgreSQL — un nom fixe ferait DROP/CREATE en concurrence.
SCRATCH_DB = f"assoportail_p3_dons_migtest_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Pages de commandes HelloAsso (fixtures de réponse API — payloads fakes)
# ---------------------------------------------------------------------------


def _item(
    item_id: int,
    amount: int,
    *,
    state: str = "Processed",
    item_type: str = "Donation",
) -> dict:
    """Un item de commande (forme API v5, avant aplatissement)."""
    return {"id": item_id, "amount": amount, "state": state, "type": item_type}


def _order(
    order_id: int,
    items: list[dict],
    *,
    order_date: str = ORDER_DATE,
    payer: dict | None = None,
) -> dict:
    """Une commande portant ``items`` — payeur par défaut « Jean Don »."""
    return {
        "id": order_id,
        "date": order_date,
        "payer": payer or {"email": "donateur@exemple.fr", "firstName": "Jean", "lastName": "Don"},
        "items": items,
    }


def _donations_page(*orders: dict) -> dict:
    """Une page ``GET /orders`` (formType=Donation) — totalPages = 1."""
    return {"data": list(orders), "pagination": {"totalPages": 1}}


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
    page: dict = dataclasses.field(
        default_factory=lambda: _donations_page()  # page vide par défaut
    )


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
# Helpers — transactions, watermark
# ---------------------------------------------------------------------------


def _make_transaction(
    app: Flask,
    source: str,
    *,
    order_id: str | None = None,
    description: str = "don test",
) -> int:
    """Insère une Transaction et renvoie son id (snapshot sans session)."""
    with app.app_context():
        txn = Transaction(
            type=TransactionType.INCOME.value,
            amount=Decimal("10.00"),
            date=date(2026, 12, 1),
            description=description,
            source=source,
            helloasso_order_id=order_id,
        )
        _db.session.add(txn)
        _db.session.commit()
        return txn.id


def _sync_state_row(app: Flask) -> date | None:
    """``last_order_date`` du watermark — None si absent."""
    with app.app_context():
        row = _db.session.get(HelloAssoSyncState, 1)
        return row.last_order_date if row is not None else None


def _transaction_count(app: Flask) -> int:
    """Nombre total de transactions en base."""
    with app.app_context():
        return len(_db.session.execute(_db.select(Transaction.id)).all())


# ---------------------------------------------------------------------------
# R1 — migration 0055 (base jetable + chaîne de révisions)
# ---------------------------------------------------------------------------


def _load_migration_module(filename: str):
    """Charge un fichier de révision alembic sans l'installer dans sys.modules."""
    path = REPO_ROOT / "migrations" / "versions" / filename
    spec = importlib.util.spec_from_file_location(f"_mig_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _server_url(database: str) -> str:
    """URL de `database` sur le même serveur, mot de passe NON masqué."""
    base = make_url(os.environ["TEST_DATABASE_URL"])
    return base.set(database=database).render_as_string(hide_password=False)


def _create_scratch_db() -> str:
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))  # noqa: S608
            conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))  # noqa: S608
    finally:
        admin.dispose()
    return _server_url(SCRATCH_DB)


def _drop_scratch_db() -> None:
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))  # noqa: S608
    finally:
        admin.dispose()


def _flask_db(args: list[str], db_url: str) -> None:
    """`flask db <args>` dans un subprocess, contre la base donnée."""
    env = {
        **os.environ,
        "FLASK_APP": "wsgi.py",
        "APP_CONFIG": "test",
        "TEST_DATABASE_URL": db_url,
    }
    proc = subprocess.run(  # noqa: S603 — argv fixe, sys.executable du venv de test
        [sys.executable, "-m", "flask", "db", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]


def _query(db_url: str, sql: str) -> list[tuple]:
    """Exécute une lecture sur la base scratch."""
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql))]
    finally:
        engine.dispose()


def _column_shape(db_url: str) -> tuple[str, str, int | None] | None:
    """(is_nullable, data_type, character_maximum_length) de la colonne, ou None."""
    rows = _query(
        db_url,
        "SELECT is_nullable, data_type, character_maximum_length"
        " FROM information_schema.columns"
        " WHERE table_name = 'transactions' AND column_name = 'helloasso_order_id'",
    )
    return (rows[0][0], rows[0][1], rows[0][2]) if rows else None


def _index_flags(db_url: str) -> list[bool]:
    """``indisunique`` de chaque index PG couvrant ``helloasso_order_id``."""
    rows = _query(
        db_url,
        "SELECT i.indisunique FROM pg_index i"  # noqa: S608
        " JOIN pg_attribute a ON a.attrelid = i.indrelid"
        "   AND a.attnum = ANY(i.indkey)"
        " WHERE i.indrelid = 'transactions'::regclass"  # noqa: S608
        "   AND a.attname = 'helloasso_order_id'",
    )
    return [r[0] for r in rows]


class TestMigration0055:
    def test_revision_chain_0054_to_0055(self) -> None:
        """Chaîne intacte : 0054 (tête P4) → 0055 ; 0055 déréférence 0054."""
        m54 = _load_migration_module("0054_tombola_helloasso_url.py")
        m55 = _load_migration_module("0055_treasury_helloasso_order_id.py")
        assert (m54.revision, m54.down_revision) == ("0054", "0053")
        assert (m55.revision, m55.down_revision) == ("0055", "0054")

    def test_column_roundtrip_on_scratch_db(self) -> None:
        """Upgrade head → colonne nullable varchar(100) unique+indexée ;
        downgrade 0054 → colonne supprimée ; replay upgrade head."""
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) == ("YES", "character varying", 100)
            flags = _index_flags(scratch)
            assert flags, "aucun index ne couvre la colonne"
            assert any(flags), "la colonne n'est pas indexée (unique)"
            _flask_db(["downgrade", "0054"], scratch)
            assert _column_shape(scratch) is None
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) is not None
        finally:
            _drop_scratch_db()


# ---------------------------------------------------------------------------
# R3 — import des dons (MD-1, MD-3, MD-4, MD-5, MD-6)
# ---------------------------------------------------------------------------


class TestDonationImport:
    def test_two_items_one_order_creates_single_transaction(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """MD-1 : 2 items Don Processed (20.00 + 15.00) → 1 Transaction 35.00 €."""
        from app.services.helloasso import sync_helloasso_donations

        helloasso_orders_api.page = _donations_page(
            _order(9101, [_item(7001, 2000), _item(7002, 1500)])
        )

        with app.test_request_context():
            created = sync_helloasso_donations(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=FROM_DATE
            )

        assert created == 1
        # MD-5 : fetch dédié formType=Donation, mêmes paramètres que adhésions.
        params = helloasso_orders_api.calls[0]["params"]
        assert params["formType"] == "Donation"
        assert params["from"] == "2026-11-01T00:00:00"
        assert helloasso_orders_api.calls[0]["url"].endswith(f"/organizations/{ORG_SLUG}/orders")

        with app.app_context():
            txn = _db.session.execute(
                _db.select(Transaction).filter_by(helloasso_order_id="9101")
            ).scalar_one()
            # MD-1 : montant = somme des centimes → euros.
            assert txn.amount == Decimal("35.00")
            assert txn.date == date(2026, 12, 1)
            assert txn.type == TransactionType.INCOME.value
            # MD-4 : description déterministe, traçable.
            assert txn.description == "Don HelloAsso — commande 9101"
            # MD-2 : source helloasso.
            assert txn.source == TransactionSource.HELLOASSO.value == "helloasso"
            # MD-3 : donateur = payeur, pas d'adresse en v5 → NULL.
            assert txn.donor_first_name == "Jean"
            assert txn.donor_name == "Jean Don"
            assert txn.donor_email == "donateur@exemple.fr"
            assert txn.donor_address is None
            assert txn.donor_zip is None
            assert txn.donor_city is None
            assert txn.donor_description is None
            assert txn.donation_type is None
            assert txn.created_by_id is None
            assert txn.category is None

        # MD-7 : watermark avancé à la date de commande importée.
        assert _sync_state_row(app) == date(2026, 12, 1)

    def test_second_run_creates_no_duplicate(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Dédup (R3) : second run sur les mêmes commandes → 0 création."""
        from app.services.helloasso import sync_helloasso_donations

        helloasso_orders_api.page = _donations_page(_order(9101, [_item(7001, 2000)]))

        with app.test_request_context():
            first = sync_helloasso_donations(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=FROM_DATE
            )
            second = sync_helloasso_donations(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=FROM_DATE
            )

        assert first == 1
        assert second == 0
        with app.app_context():
            rows = _db.session.execute(
                _db.select(Transaction.id).filter_by(helloasso_order_id="9101")
            ).all()
            assert len(rows) == 1

    def test_refunded_and_cancelled_items_create_nothing(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """MD-6 : items Refunded/Cancelled → skip ; type ≠ Donation → skip."""
        from app.services.helloasso import sync_helloasso_donations

        helloasso_orders_api.page = _donations_page(
            _order(
                9101,
                [_item(7001, 2000, state="Refunded"), _item(7002, 1500, state="Cancelled")],
            ),
            _order(9102, [_item(7003, 3000, item_type="Membership")]),
        )

        with app.test_request_context():
            created = sync_helloasso_donations(
                CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=FROM_DATE
            )

        assert created == 0
        assert _transaction_count(app) == 0

    def test_savepoint_isolates_failing_order(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """MD-6 : échec d'insert sur une commande → warning nommé (id + montant),
        les autres commandes sont importées, le run se termine normalement."""
        from app.services.helloasso import sync_helloasso_donations

        # Email > 255 caractères → erreur de flush isolée sur la commande 9101.
        long_email = "x" * 300 + "@exemple.fr"
        helloasso_orders_api.page = _donations_page(
            _order(
                9101,
                [_item(7001, 1000), _item(7002, 2000)],
                payer={"email": long_email, "firstName": "Jean", "lastName": "Don"},
            ),
            _order(9102, [_item(7003, 5000)]),
        )

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            with app.test_request_context():
                created = sync_helloasso_donations(
                    CLIENT_ID, CLIENT_SECRET, ORG_SLUG, from_date=FROM_DATE
                )

        assert created == 1
        with app.app_context():
            txn = _db.session.execute(
                _db.select(Transaction).filter_by(helloasso_order_id="9102")
            ).scalar_one()
            assert txn.amount == Decimal("50.00")
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("9101" in m and "30.00" in m for m in warnings), warnings


# ---------------------------------------------------------------------------
# R2 — exclusion CERFA des dons importés (MD-2)
# ---------------------------------------------------------------------------


class TestCerfaExclusion:
    def test_helloasso_source_is_cerfa_ineligible(self, app: Flask) -> None:
        """Source helloasso hors ``_CERFA_SOURCES`` → redirect (inéligible)."""
        from app.blueprints.treasury.routes import _donation_or_redirect

        tid = _make_transaction(app, TransactionSource.HELLOASSO.value, order_id="9101")

        with app.test_request_context():
            txn, second = _donation_or_redirect(tid)

        assert txn is not None
        assert second is not None, "une source helloasso doit être redirigée"
        assert second.status_code == 302
        assert f"/treasury/{tid}" in second.headers["Location"]

    def test_manual_donation_is_cerfa_eligible(self, app: Flask) -> None:
        """Cas témoin : une source ``donation`` manuelle reste éligible."""
        from app.blueprints.treasury.routes import _donation_or_redirect
        from app.models.config import AssociationConfig

        with app.app_context():
            cfg = AssociationConfig.get()
            cfg.name = "Asso Test"
            _db.session.commit()

        tid = _make_transaction(app, TransactionSource.DONATION.value)

        with app.test_request_context():
            _txn, second = _donation_or_redirect(tid)

        assert second is None


# ---------------------------------------------------------------------------
# R4 — orchestration de la tâche (MD-7)
# ---------------------------------------------------------------------------


class TestTaskOrchestration:
    def _set_credentials(self, app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", CLIENT_ID)
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", ORG_SLUG)

    def test_task_calls_both_syncs_with_combined_summary(
        self, app: Flask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Adhésions PUIS dons (mêmes gardes), résumé combiné."""
        import app.services.helloasso as helloasso_service
        from app.tasks.helloasso_sync import sync_helloasso

        calls: list[tuple[str, tuple]] = []

        def fake_memberships(cid: str, csec: str, slug: str, from_date=None) -> int:
            calls.append(("membership", (cid, csec, slug)))
            return 2

        def fake_donations(cid: str, csec: str, slug: str, from_date=None) -> int:
            calls.append(("donation", (cid, csec, slug)))
            return 3

        monkeypatch.setattr(helloasso_service, "sync_helloasso_memberships", fake_memberships)
        monkeypatch.setattr(helloasso_service, "sync_helloasso_donations", fake_donations)
        self._set_credentials(app, monkeypatch)

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "imported 2 new membership(s), 3 donation(s)"
        assert [name for name, _ in calls] == ["membership", "donation"]
        assert calls[0][1] == (CLIENT_ID, CLIENT_SECRET, ORG_SLUG)
        assert calls[1][1] == (CLIENT_ID, CLIENT_SECRET, ORG_SLUG)

    def test_sync_disabled_skips_both(self, app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
        """``sync_enabled=False`` → skip, aucune synchro appelée."""
        import app.services.helloasso as helloasso_service
        from app.models.helloasso import HelloAssoSettings
        from app.tasks.helloasso_sync import sync_helloasso

        called: list[str] = []
        monkeypatch.setattr(
            helloasso_service, "sync_helloasso_memberships", lambda *a, **k: called.append("m")
        )
        monkeypatch.setattr(
            helloasso_service, "sync_helloasso_donations", lambda *a, **k: called.append("d")
        )
        self._set_credentials(app, monkeypatch)
        with app.app_context():
            _db.session.add(HelloAssoSettings(id=1, sync_enabled=False))
            _db.session.commit()

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "skipped: sync disabled in portal settings"
        assert called == []

    def test_missing_credentials_skip_both(
        self, app: Flask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Credentials manquants → skip, aucune synchro appelée."""
        import app.services.helloasso as helloasso_service
        from app.tasks.helloasso_sync import sync_helloasso

        called: list[str] = []
        monkeypatch.setattr(
            helloasso_service, "sync_helloasso_memberships", lambda *a, **k: called.append("m")
        )
        monkeypatch.setattr(
            helloasso_service, "sync_helloasso_donations", lambda *a, **k: called.append("d")
        )
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", "")
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", "")
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", "")

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "skipped: credentials missing"
        assert called == []


# ---------------------------------------------------------------------------
# R5 — micro-UI trésorerie (MD-8)
# ---------------------------------------------------------------------------


class TestTreasuryUi:
    def test_filter_dropdown_contains_helloasso_option(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Dropdown filtre : option ``helloasso`` « HelloAsso »."""
        body = bureau_client.get("/treasury/").data.decode()
        assert 'value="helloasso"' in body
        assert ">HelloAsso</option>" in body

    def test_detail_shows_helloasso_label(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Libellé de source « HelloAsso » en détail (description sans le mot)."""
        tid = _make_transaction(app, TransactionSource.HELLOASSO.value, description="don test")
        body = bureau_client.get(f"/treasury/{tid}").data.decode()
        assert "HelloAsso" in body

    def test_export_xlsx_contains_helloasso_source_label(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """``source_labels`` de l'export : la source helloasso rend « HelloAsso »."""
        import io

        from openpyxl import load_workbook

        _make_transaction(app, TransactionSource.HELLOASSO.value, description="don test")
        response = bureau_client.get("/treasury/export.xlsx")
        assert response.status_code == 200
        workbook = load_workbook(io.BytesIO(response.data))
        worksheet = workbook["Transactions"]
        labels = [row[0].value for row in worksheet.iter_rows(min_col=6, max_col=6)]
        assert "HelloAsso" in labels
