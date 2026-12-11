"""Tests unitaires — HelloAsso P4 : lien billetterie + import des billets tombola.

Contrat : specs/2026-12-11-helloasso-p4-tombola.md —
  - R1 migration 0054 : ``tombolas.helloasso_url`` (String(500), nullable) ;
  - R2 saisie de l'URL dans la modale d'édition (chaîne vide → NULL) ;
  - R3 boutons conditionnels de la page tombola (URL renseignée ou non) ;
  - R4 service d'import : résolution URL → formulaire (``GET /forms``,
    match ``url`` puis ``formSlug``), filtrage ``state == "Processed"``,
    mapping 1 item = 1 ``TombolaTicket`` (``order_ref`` = id commande,
    ``ticket_number`` NULL — MD-1), dédup commande (R4.5), transaction
    tout-ou-rien (R4.6), résumé flash (R4.7) ;
  - R5 (ce fichier).

``HelloAssoClient`` est mocké À LA FRONTIÈRE DE SES METHODES (tests de
service, via la route) ou à la frontière ``httpx`` (tests de parsing des
nouveaux endpoints) — **aucun appel réseau**. Migration 0054 vérifiée sur
base PostgreSQL jetable (pattern ``flask db`` de test_rbac_soutien_migration).

Credentials : fakes uniquement. E-mails : @example.com / @test.com uniquement.
"""

from __future__ import annotations

import dataclasses
import io
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.extensions import db as _db
from app.models.tombola import Tombola, TombolaTicket
from app.services.helloasso import (
    HelloAssoClient,
    HelloAssoForm,
    HelloAssoFormsPage,
    HelloAssoItem,
    HelloAssoPage,
    import_tombola_helloasso,
)

# ---------------------------------------------------------------------------
# Constantes — credentials factices (jamais réels), URLs de test
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

FORM_URL = "https://www.helloasso.com/associations/asso-test/formulaires/tombola-2026"

REPO_ROOT = Path(__file__).resolve().parents[2]
# Suffixe unique par run : d'autres sessions/lots peuvent partager le même
# serveur PostgreSQL — un nom fixe ferait DROP/CREATE en concurrence.
SCRATCH_DB = f"assoportail_tombola_migtest_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Fixtures de réponse API (payloads — aucune donnée réelle)
# ---------------------------------------------------------------------------


def _form(
    url: str = FORM_URL,
    form_type: str = "PaymentForm",
    form_slug: str = "tombola-2026",
) -> dict:
    """Un ``FormLightModel`` (GET /forms) — champs camelCase de l'API v5."""
    return {
        "url": url,
        "formType": form_type,
        "formSlug": form_slug,
        "title": "Tombola 2026",
        "state": "Published",
        "organizationSlug": ORG_SLUG,
    }


def _item(
    item_id: int,
    *,
    state: str = "Processed",
    order_id: int = 9001,
    user: dict | None = None,
    payer: dict | None = None,
) -> dict:
    """Un item à plat (forme aplatie déjà résolue par le client) + sa commande.

    ``payer`` par défaut : e-mail présent. Passer ``payer={"email": None, …}``
    pour le cas « ni user ni payer avec e-mail » (R4.4).
    """
    return {
        "id": item_id,
        "amount": 2000,
        "state": state,
        "type": "Payment",
        "user": user,
        "order": {
            "id": order_id,
            "date": "2026-12-01T10:00:00+00:00",
            "payer": payer
            or {
                "email": "payeur@exemple.com",
                "firstName": "Marie",
                "lastName": "Patient",
            },
        },
    }


def _user(email: str, first: str, last: str) -> dict:
    return {"email": email, "firstName": first, "lastName": last}


# ---------------------------------------------------------------------------
# Stub HelloAssoClient — méthodes mockées, ZÉRO réseau
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class HelloAssoApiStub:
    """Réponses configurables + appels capturés du client HelloAsso mocké."""

    # Une entrée par page de /forms ; une entrée par page d'orders.
    forms: list[list[dict]] = dataclasses.field(default_factory=list)
    orders: list[list[dict]] = dataclasses.field(default_factory=list)
    # Levée systématiquement par get_form_orders (tests d'erreur R4.6).
    orders_error: BaseException | None = None
    form_calls: list[int] = dataclasses.field(default_factory=list)
    order_calls: list[tuple[str, str, int]] = dataclasses.field(default_factory=list)


@pytest.fixture
def helloasso_api(monkeypatch: pytest.MonkeyPatch) -> HelloAssoApiStub:
    """Mocker ``HelloAssoClient.get_forms`` / ``get_form_orders`` (spéc R5)."""
    stub = HelloAssoApiStub()

    def fake_get_forms(self: HelloAssoClient, page_index: int = 1, page_size: int = 100):
        stub.form_calls.append(page_index)
        forms = stub.forms[page_index - 1] if page_index <= len(stub.forms) else []
        return HelloAssoFormsPage(
            data=[HelloAssoForm(**f) for f in forms], total_pages=max(len(stub.forms), 1)
        )

    def fake_get_form_orders(
        self: HelloAssoClient,
        form_type: str,
        form_slug: str,
        page_index: int = 1,
        page_size: int = 100,
    ):
        stub.order_calls.append((form_type, form_slug, page_index))
        if stub.orders_error is not None:
            raise stub.orders_error
        items = stub.orders[page_index - 1] if page_index <= len(stub.orders) else []
        return HelloAssoPage(data=[HelloAssoItem(**i) for i in items], total_pages=1)

    monkeypatch.setattr(HelloAssoClient, "get_forms", fake_get_forms)
    monkeypatch.setattr(HelloAssoClient, "get_form_orders", fake_get_form_orders)
    return stub


@pytest.fixture(autouse=True)
def clean_token_cache(app: Flask) -> Iterator[None]:
    """Purger les clés ``helloasso:*`` avant et après chaque test (isolation Redis).

    Même pattern que test_helloasso_sync_p2 : les tests de parsing appellent
    la vraie couche token (httpx mocké) qui met l'access_token en cache.
    """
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
# Helpers — tombolas, billets, frontière httpx (tests de parsing client)
# ---------------------------------------------------------------------------


def _make_tombola(
    app: Flask,
    bureau_user,
    helloasso_url: str | None = None,
    anonymized: bool = False,
) -> int:
    """Insère une tombola et renvoie son id (snapshot sans session)."""
    with app.app_context():
        tombola = Tombola(
            name="Tombola test",
            created_by_id=bureau_user.id,
            helloasso_url=helloasso_url,
            anonymized_at=datetime.now(UTC) if anonymized else None,
        )
        _db.session.add(tombola)
        _db.session.commit()
        return tombola.id


def _tickets(app: Flask, tombola_id: int) -> list[TombolaTicket]:
    """Tous les billets d'une tombola (attributs déjà chargés, hors session)."""
    with app.app_context():
        return list(
            _db.session.scalars(
                _db.select(TombolaTicket).where(TombolaTicket.tombola_id == tombola_id)
            ).all()
        )


def _mock_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mocker ``httpx.post`` (endpoint OAuth2 token) : client_credentials réussi."""

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        payload = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": "jeton-acces-TEST",
            "refresh_token": "jeton-refresh-TEST",
        }
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx, "post", fake_post)


def _mock_api_client(monkeypatch: pytest.MonkeyPatch, captured: dict, payload: dict) -> None:
    """Mocker ``httpx.Client`` : l'API répond ``payload``, appels capturés."""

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
            captured["url"] = url
            captured["params"] = params
            captured["headers"] = headers
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "Client", FakeClient)


def _http_error(status: int) -> httpx.HTTPStatusError:
    """Une ``HTTPStatusError`` réaliste (même construction que la prod)."""
    request = httpx.Request("GET", "https://api.helloasso.com/v5/organizations/asso-test/forms")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("server error", request=request, response=response)


# ---------------------------------------------------------------------------
# R5.1 — migration 0054 sur base jetable (pattern test_rbac_soutien_migration)
# ---------------------------------------------------------------------------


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


def _column_shape(db_url: str) -> tuple[str, str, int | None] | None:
    """(is_nullable, data_type, character_maximum_length) de ``helloasso_url``."""
    rows = _query(
        db_url,
        "SELECT is_nullable, data_type, character_maximum_length"
        " FROM information_schema.columns"
        " WHERE table_name = 'tombolas' AND column_name = 'helloasso_url'",
    )
    return (rows[0][0], rows[0][1], rows[0][2]) if rows else None


def _query(db_url: str, sql: str) -> list[tuple]:
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql))]
    finally:
        engine.dispose()


class TestMigration0054:
    def test_helloasso_url_column_roundtrip(self) -> None:
        """Upgrade head → colonne nullable varchar(500) ; downgrade → drop ; replay."""
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) == ("YES", "character varying", 500)
            _flask_db(["downgrade", "0053"], scratch)
            assert _column_shape(scratch) is None
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) is not None
        finally:
            _drop_scratch_db()


class TestHelloAssoUrlColumn:
    def test_accepts_null_and_value(self, app: Flask, bureau_user) -> None:
        """R5.1 (niveau modèle) : NULL accepté, valeur lue à l'identique."""
        tid_null = _make_tombola(app, bureau_user, helloasso_url=None)
        tid_value = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        with app.app_context():
            assert _db.session.get(Tombola, tid_null).helloasso_url is None
            assert _db.session.get(Tombola, tid_value).helloasso_url == FORM_URL


# ---------------------------------------------------------------------------
# R5.2 — modale d'édition : champ présent, persistance, chaîne vide → NULL
# ---------------------------------------------------------------------------


class TestEditModal:
    def test_modal_contains_helloasso_url_field(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user)
        body = bureau_client.get(f"/tombola/{tid}").data.decode()
        assert "Lien billetterie HelloAsso" in body
        assert 'name="helloasso_url"' in body
        assert 'type="url"' in body
        assert 'id="edit-helloasso-url"' in body

    def test_edit_persists_url(self, app: Flask, bureau_client: FlaskClient, bureau_user) -> None:
        tid = _make_tombola(app, bureau_user)
        bureau_client.post(
            f"/tombola/{tid}/edit",
            data={"name": "Tombola test", "draw_date": "", "helloasso_url": FORM_URL},
            follow_redirects=True,
        )
        with app.app_context():
            assert _db.session.get(Tombola, tid).helloasso_url == FORM_URL

    def test_edit_empty_url_stored_as_null(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        bureau_client.post(
            f"/tombola/{tid}/edit",
            data={"name": "Tombola test", "draw_date": "", "helloasso_url": "   "},
            follow_redirects=True,
        )
        with app.app_context():
            assert _db.session.get(Tombola, tid).helloasso_url is None

    def test_edit_rejects_non_http_scheme(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        """Garde http(s) : un ``javascript:`` stocké ne devient pas un href piégé."""
        tid = _make_tombola(app, bureau_user)
        response = bureau_client.post(
            f"/tombola/{tid}/edit",
            data={"name": "Tombola test", "draw_date": "", "helloasso_url": "javascript:alert(1)"},
            follow_redirects=True,
        )
        assert "http(s)" in response.data.decode()
        with app.app_context():
            assert _db.session.get(Tombola, tid).helloasso_url is None


# ---------------------------------------------------------------------------
# R5.3 — boutons conditionnels de la page detail
# ---------------------------------------------------------------------------


class TestDetailHelloAssoButtons:
    def test_buttons_shown_when_url_set(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        body = bureau_client.get(f"/tombola/{tid}").data.decode()
        # Lien externe vers l'URL stockée.
        assert "Billetterie HelloAsso" in body
        assert FORM_URL in body
        assert 'target="_blank"' in body
        assert 'rel="noopener"' in body
        # Bouton d'import → POST tombola.import_helloasso.
        assert f"/tombola/{tid}/import-helloasso" in body

    def test_buttons_hidden_when_url_unset(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user)
        body = bureau_client.get(f"/tombola/{tid}").data.decode()
        assert "Billetterie HelloAsso" not in body
        assert "import-helloasso" not in body


# ---------------------------------------------------------------------------
# R5.4–R5.7 — import via la route (HelloAssoClient mocké, aucun réseau)
# ---------------------------------------------------------------------------


class TestImportRoute:
    def test_happy_path_creates_one_ticket_per_item(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """2 commandes Processed : email bénéficiaire, repli payer, order_ref, n° NULL."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [
            [
                _item(501, order_id=9001, user=_user("alice@example.com", "Alice", "Martin")),
                _item(
                    502,
                    order_id=9002,
                    payer={"email": "paul@example.com", "firstName": "Paul", "lastName": "Curie"},
                ),
            ]
        ]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert "2 billet(s) importé(s)" in body
        assert "0 commande(s) déjà importée(s)" in body
        assert "0 item(s) skippé(s)" in body

        tickets = {t.order_ref: t for t in _tickets(app, tid)}
        assert set(tickets) == {"9001", "9002"}
        alice = tickets["9001"]
        assert alice.email == "alice@example.com"
        assert (alice.first_name, alice.last_name) == ("Alice", "Martin")
        assert alice.ticket_number is None  # MD-1 : numérotation via assign
        assert alice.phone is None
        paul = tickets["9002"]  # pas de user → repli payer
        assert paul.email == "paul@example.com"
        assert (paul.first_name, paul.last_name) == ("Paul", "Curie")
        # La résolution a bien appelé /forms puis /orders du formulaire matché.
        assert helloasso_api.order_calls == [("PaymentForm", "tombola-2026", 1)]

    def test_second_import_is_idempotent(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """R5.5 — dédup commande : second import identique → 0 nouveau billet."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [
            [_item(501, order_id=9001, user=_user("alice@example.com", "Alice", "Martin"))]
        ]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert "0 billet(s) importé(s)" in body
        assert "1 commande(s) déjà importée(s)" in body
        assert len(_tickets(app, tid)) == 1

    def test_skips_non_processed_and_emailless_items(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """R5.6 — item non Processed et item sans e-mail skippés et comptés."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [
            [
                # Commande entièrement non traitée → 0 billet.
                _item(601, order_id=9101, state="Refunded", user=_user("x@example.com", "X", "Y")),
                # Item Processed sans e-mail (ni user, ni payer) → skippé.
                _item(
                    602,
                    order_id=9102,
                    user=None,
                    payer={"email": None, "firstName": "Sans", "lastName": "Email"},
                ),
                # Seul item importable.
                _item(603, order_id=9103, user=_user("ok@example.com", "Ok", "Good")),
            ]
        ]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert "1 billet(s) importé(s)" in body
        assert "2 item(s) skippé(s)" in body

        tickets = _tickets(app, tid)
        assert len(tickets) == 1
        assert tickets[0].order_ref == "9103"
        assert tickets[0].email == "ok@example.com"

    def test_unknown_form_aborts_import(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """R5.7 — aucun formulaire ne matche : flash erreur, 0 billet, pas d'orders."""
        helloasso_api.forms = [
            [
                _form(
                    url="https://www.helloasso.com/associations/autre/formulaires/autre",
                    form_slug="autre",
                )
            ]
        ]
        helloasso_api.orders = [[_item(701, order_id=9201)]]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert "alert-danger" in body
        assert "introuvable" in body.lower() or "correspond" in body
        assert _tickets(app, tid) == []
        # Aucune commande récupérée : la résolution a avorté avant.
        assert helloasso_api.order_calls == []

    def test_form_resolution_walks_pages(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """/forms paginé : le formulaire matché en page 2 est résolu."""
        helloasso_api.forms = [
            [
                _form(
                    url="https://www.helloasso.com/associations/x/formulaires/autre",
                    form_slug="autre",
                )
            ],
            [_form()],
        ]
        helloasso_api.orders = [[_item(801, order_id=9301, user=_user("z@example.com", "Z", "Z"))]]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        assert "1 billet(s) importé(s)" in response.data.decode()
        assert helloasso_api.form_calls == [1, 2]
        assert len(_tickets(app, tid)) == 1

    def test_api_error_rolls_back_and_flashes(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """R4.6 — erreur API : rollback, 0 billet, flash d'erreur (pas de 500)."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders_error = _http_error(500)
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert response.status_code == 200  # pas de 500
        assert "alert-danger" in body
        assert "HTTP 500" in body
        assert _tickets(app, tid) == []

    def test_unexpected_error_rolls_back_everything(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """R4.6 — échec en cours d'écriture : transaction tout-ou-rien (0 billet)."""
        helloasso_api.forms = [[_form()]]
        # E-mail > 254 caractères : la colonne String(254) rejette à la fin ;
        # le billet « bon » déjà ajouté doit être rolled back avec.
        helloasso_api.orders = [
            [
                _item(1001, order_id=9401, user=_user("bon@example.com", "Bon", "Plan")),
                _item(
                    1002,
                    order_id=9402,
                    user=_user("x" * 250 + "@example.com", "Trop", "Long"),
                ),
            ]
        ]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        body = response.data.decode()
        assert response.status_code == 200
        assert "alert-danger" in body
        assert _tickets(app, tid) == []

    def test_service_callable_directly(self, app: Flask, helloasso_api) -> None:
        """Le service est appelable hors route (contrat R4, surface MD-6)."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [
            [_item(1101, order_id=9501, user=_user("direct@example.com", "Dir", "Act"))]
        ]
        with app.app_context():
            tid = _make_tombola(app, _bureau_info(app), helloasso_url=FORM_URL)
            tombola = _db.session.get(Tombola, tid)
            result = import_tombola_helloasso(tombola, FORM_URL)
        assert result.error is None
        assert result.imported == 1
        assert result.orders_already_imported == 0
        assert result.skipped_items == 0


def _bureau_info(app: Flask):
    """Un compte bureau inséré pour les tests hors route (rôle BUREAU).

    Renvoie un objet minimal ``.id`` — même interface que ``UserInfo`` du
    conftest pour ``_make_tombola``.
    """
    import types

    from app.models.user import User, UserRole

    with app.app_context():
        user = User(
            email="bureau-hs@example.com",
            first_name="Bo",
            last_name="Rureau",
            role=UserRole.BUREAU,
            is_active=True,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        _db.session.add(user)
        _db.session.commit()
        return types.SimpleNamespace(id=user.id)


# ---------------------------------------------------------------------------
# R5.8 — contrôle d'accès : même comportement que upload
# ---------------------------------------------------------------------------


class TestImportAccess:
    def test_anonymous_redirected_like_upload(
        self, app: Flask, client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        upload = client.post(f"/tombola/{tid}/upload", follow_redirects=False)
        import_resp = client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=False)
        assert import_resp.status_code == upload.status_code == 302
        # Même mécanisme que upload : redirection vers la page de login.
        assert import_resp.headers["Location"].startswith("/auth/login")
        assert upload.headers["Location"].startswith("/auth/login")

    def test_member_forbidden_like_upload(
        self, app: Flask, auth_client: FlaskClient, bureau_user
    ) -> None:
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        upload = auth_client.post(f"/tombola/{tid}/upload", follow_redirects=False)
        import_resp = auth_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=False)
        assert import_resp.status_code == upload.status_code == 403

    def test_anonymized_tombola_refused(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """Cohérence RGPD : comme upload/assign, une tombola archivée refuse l'import."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [[_item(1201, order_id=9601, user=_user("a@example.com", "A", "B"))]]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL, anonymized=True)

        response = bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        assert "archivée" in response.data.decode()
        assert _tickets(app, tid) == []
        assert helloasso_api.form_calls == []


# ---------------------------------------------------------------------------
# R5.9 — non-régression : assign + tirage sur billets importés, upload CSV inchangé
# ---------------------------------------------------------------------------


class TestNonRegression:
    def test_assign_numbers_imported_tickets_then_draw(
        self, app: Flask, bureau_client: FlaskClient, bureau_user, helloasso_api
    ) -> None:
        """MD-1 : billets importés (n° NULL) numérotés par assign, puis tirage OK."""
        helloasso_api.forms = [[_form()]]
        helloasso_api.orders = [
            [
                _item(1301, order_id=9701, user=_user("a1@example.com", "Un", "Billet")),
                _item(1302, order_id=9702, user=_user("a2@example.com", "Deux", "Billets")),
                _item(1303, order_id=9703, user=_user("a3@example.com", "Trois", "Billets")),
            ]
        ]
        tid = _make_tombola(app, bureau_user, helloasso_url=FORM_URL)
        bureau_client.post(f"/tombola/{tid}/import-helloasso", follow_redirects=True)
        assert all(t.ticket_number is None for t in _tickets(app, tid))

        response = bureau_client.post(
            f"/tombola/{tid}/assign",
            data={"range_min": "1", "range_max": "100"},
            follow_redirects=True,
        )
        assert "3 numéros attribués" in response.data.decode()
        tickets = _tickets(app, tid)
        numbers = [t.ticket_number for t in tickets]
        assert all(n is not None for n in numbers)
        assert len(set(numbers)) == 3
        assert all(1 <= n <= 100 for n in numbers if n is not None)

        draw = bureau_client.post(
            f"/tombola/{tid}/set-winner",
            data={"action": "draw"},
            follow_redirects=True,
        )
        assert "Gagnant désigné" in draw.data.decode()
        with app.app_context():
            assert _db.session.get(Tombola, tid).winner_ticket_id is not None

    def test_csv_upload_unchanged(
        self, app: Flask, bureau_client: FlaskClient, bureau_user
    ) -> None:
        """L'upload CSV conserve son comportement (supprimer-réinsérer, flash existant)."""
        tid = _make_tombola(app, bureau_user)
        csv_data = (
            b"email,last_name,first_name\r\n"
            b"csv1@example.com,Dupont,Alice\r\n"
            b"csv2@example.com,Durant,Bob\r\n"
        )
        response = bureau_client.post(
            f"/tombola/{tid}/upload",
            data={"file": (io.BytesIO(csv_data), "billets.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert "2 billets importés." in response.data.decode()
        tickets = _tickets(app, tid)
        assert len(tickets) == 2
        assert {t.email for t in tickets} == {"csv1@example.com", "csv2@example.com"}
        assert all(t.order_ref is None for t in tickets)


# ---------------------------------------------------------------------------
# Nouveaux endpoints du client — parsing à la frontière httpx (aucun réseau)
# ---------------------------------------------------------------------------


class TestClientFormEndpoints:
    def test_get_forms_parses_payload(self, app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: dict = {}
        payload = {"data": [_form()], "pagination": {"totalPages": 1}}
        _mock_token(monkeypatch)
        _mock_api_client(monkeypatch, captured, payload)

        with app.app_context():
            client = HelloAssoClient(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)
            page = client.get_forms(page_index=2, page_size=50)

        assert isinstance(page, HelloAssoFormsPage)
        assert page.total_pages == 1
        form = page.data[0]
        assert form.url == FORM_URL
        assert form.form_type == "PaymentForm"
        assert form.form_slug == "tombola-2026"
        assert form.organization_slug == ORG_SLUG
        assert captured["url"] == "https://api.helloasso.com/v5/organizations/asso-test/forms"
        assert captured["params"] == {"pageIndex": 2, "pageSize": 50}
        assert captured["headers"]["Authorization"] == "Bearer jeton-acces-TEST"

    def test_get_form_orders_flattens_items(
        self, app: Flask, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Les items sont aplatis sous leur commande (même forme que /orders)."""
        captured: dict = {}
        payload = {
            "data": [
                {
                    "id": 9001,
                    "date": "2026-12-01T10:00:00+00:00",
                    "payer": {"email": "p@example.com", "firstName": "P", "lastName": "Q"},
                    "items": [
                        {"id": 501, "amount": 2000, "state": "Processed", "type": "Payment"},
                        {
                            "id": 502,
                            "amount": 3000,
                            "state": "Refunded",
                            "type": "Payment",
                            "user": {"email": "u@example.com", "firstName": "U", "lastName": "S"},
                        },
                    ],
                }
            ],
            "pagination": {"totalPages": 1},
        }
        _mock_token(monkeypatch)
        _mock_api_client(monkeypatch, captured, payload)

        with app.app_context():
            client = HelloAssoClient(CLIENT_ID, CLIENT_SECRET, ORG_SLUG)
            page = client.get_form_orders("PaymentForm", "tombola-2026")

        assert isinstance(page, HelloAssoPage)
        assert len(page.data) == 2
        assert page.data[0].order.id == 9001
        assert page.data[0].order.payer.email == "p@example.com"
        assert page.data[1].user is not None
        assert page.data[1].user.email == "u@example.com"
        assert captured["url"].endswith(
            "/organizations/asso-test/forms/PaymentForm/tombola-2026/orders"
        )
