"""Unit tests — synchro HelloAsso « chemin unique » + qualification manuelle.

Contrat : specs/2026-12-10-rbac-soutiens.md §3 point 4 + R3/R7 :
  - R3 : tout item ``Membership``/``Processed`` monte un compte ``User``
    (``is_active=False``) + une ``Membership`` (source HELLOASSO, dédup par
    ``helloasso_item_id``) ; rôle déduit des ``supporter_patterns`` :
    soutien → ``UserRole.SOUTIEN`` + ``SOUTIEN_DEFAULT_PERMISSIONS``,
    sinon → ``UserRole.MEMBER`` + ``MEMBER_DEFAULT_PERMISSIONS`` ; compte
    existant → rôle inchangé ; notification bureau enrichie du rôle suggéré
    (comptes nouvellement créés uniquement) ;
  - garde « commande ambiguë » (hotfix R4) étendue aux items actifs ET
    soutien : ≥ 2 items adhérents sans email distinguable → skip total +
    warning + persistance des items en ``helloasso_pending_items`` (R7) ;
  - R7 : les items skippés (commande ambiguë, email absent, item malformé)
    sont PERSISTÉS (raison ``ambiguous_order`` / ``malformed``, statut
    ``pending``) au lieu d'un simple warning ; dédup par ``helloasso_item_id``.

Non-régression P2b (comportements inchangés, portés depuis
``test_helloasso_supporters.py``) : classification par patterns (sous-chaîne
insensible à la casse, défauts sûrs), watermark, priorité ``from_date``,
modèle ``HelloAssoSettings``, activation de la tâche.

Données FICTIVES uniquement (repo open source) ; httpx mocké À LA FRONTIÈRE
HTTP (même pattern que ``test_helloasso_hotfix_sync.py``) — aucun réseau.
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

from app.extensions import db as _db
from app.models.helloasso import (
    HelloAssoPendingItem,
    HelloAssoPendingReason,
    HelloAssoPendingStatus,
    HelloAssoSettings,
    HelloAssoSyncState,
)
from app.models.member import Membership, MembershipSource
from app.models.user import (
    MEMBER_DEFAULT_PERMISSIONS,
    SOUTIEN_DEFAULT_PERMISSIONS,
    User,
    UserRole,
)
from app.services.helloasso import sync_helloasso_memberships

# ---------------------------------------------------------------------------
# Constantes — credentials et données factices (jamais réelles)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN = "jeton-acces-TEST"

ORDER_DATE = "2026-12-01T10:00:00+00:00"
ORDER_DAY = date(2026, 12, 1)
EXPIRES_AT = date(2027, 12, 1)  # order_date + 365 j (MEMBERSHIP_DURATION_DAYS)

SUPPORTER_NAME = "Membre de soutien TEST 2027"
ACTIVE_NAME = "Adhésion TEST 2027"

# Bénéficiaire soutien fictif (item.user avec email).
SUPPORTER_USER = {"email": "soutien@exemple.fr", "firstName": "Sam", "lastName": "Soutin"}


# ---------------------------------------------------------------------------
# Pages de commandes HelloAsso (fixtures de réponse API — données fictives)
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


def _order(
    order_id: int = 9001,
    *items: dict,
    payer_email: str | None = "payeur@exemple.fr",
    order_date: str = ORDER_DATE,
) -> dict:
    """Une commande ; ``payer_email=None`` → payer SANS email (cas prod R1)."""
    payer: dict = {"firstName": "Paul", "lastName": "Payeur"}
    if payer_email is not None:
        payer["email"] = payer_email
    return {
        "id": order_id,
        "date": order_date,
        "payer": payer,
        "items": list(items),
    }


def _page(*orders: dict) -> dict:
    """Une page d'API portant les commandes données."""
    return {"data": list(orders), "pagination": {"totalPages": 1}}


# ---------------------------------------------------------------------------
# Stubs httpx — frontière token (POST) et frontière API orders (Client)
# ---------------------------------------------------------------------------


@pytest.fixture
def helloasso_token_api(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Mocker ``httpx.post`` (endpoint de token) : client_credentials réussi.

    Renvoie la liste des URL appelées (vide = aucun échange de token).
    """
    calls: list[str] = []

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        calls.append(url)
        payload = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": ACCESS_TOKEN,
            "refresh_token": "jeton-refresh-TEST",
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


@dataclasses.dataclass
class HelloAssoOrdersStub:
    """Appels captés par le faux ``httpx.Client`` (API orders) + page servie."""

    calls: list[dict] = dataclasses.field(default_factory=list)
    page: dict = dataclasses.field(default_factory=_page)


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


def _pending_items(app: Flask) -> list[HelloAssoPendingItem]:
    """Toutes les lignes ``helloasso_pending_items``."""
    with app.app_context():
        return list(_db.session.scalars(_db.select(HelloAssoPendingItem)))


def _memberships(app: Flask) -> list[Membership]:
    """Toutes les lignes ``memberships``."""
    with app.app_context():
        return list(_db.session.scalars(_db.select(Membership)))


def _count(app: Flask, model: type) -> int:
    """Nombre de lignes d'un modèle."""
    from sqlalchemy import func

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


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Messages des warnings loggés par le service de synchro."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name == "app.services.helloasso"
    ]


# ---------------------------------------------------------------------------
# R3 — chemin unique : rôle déduit des patterns, compte + adhésion
# ---------------------------------------------------------------------------


class TestSinglePathRoles:
    """Tout item monte un compte + une Membership ; rôle = motifs HelloAsso."""

    def test_supporter_item_creates_soutien_account_and_membership(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Item « soutien » → User(role=soutien, inactif, permissions vides)
        + Membership (source HELLOASSO, dédup item, dates commande + 365 j)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, 1000, name=SUPPORTER_NAME, user=SUPPORTER_USER))
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "soutien@exemple.fr")
        assert user is not None
        assert user.role == UserRole.SOUTIEN
        assert user.is_active is False  # compte en attente — le bureau valide
        assert user.effective_permissions == []
        assert set(SOUTIEN_DEFAULT_PERMISSIONS) == set()
        (membership,) = _memberships(app)
        assert membership.user_id == user.id
        assert membership.source == MembershipSource.HELLOASSO
        assert membership.helloasso_item_id == 501
        assert membership.helloasso_order_id == "9001"
        assert membership.amount == Decimal("10.00")
        assert membership.started_at == ORDER_DAY
        assert membership.expires_at == EXPIRES_AT
        assert membership.is_pending is False

    def test_active_item_creates_member_account_with_member_permissions(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Item actif → role=member + MEMBER_DEFAULT_PERMISSIONS (R3)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, 2000, name=ACTIVE_NAME, user=SUPPORTER_USER))
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "soutien@exemple.fr")
        assert user is not None
        assert user.role == UserRole.MEMBER
        assert set(user.effective_permissions) == set(MEMBER_DEFAULT_PERMISSIONS)
        assert _count(app, Membership) == 1

    def test_existing_user_role_is_not_modified(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Email du payeur déjà au portail → adhésion montée sur le compte
        existant, RÔLE INCHANGÉ, aucune notification (le bureau qualifie)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(
                9001,
                # Item sans user.email → repli payeur (R2 hotfix) : le compte
                # existant du payeur porte l'adhésion.
                _item(501, 1000, name=SUPPORTER_NAME),
                payer_email="bureau@test.com",
            )
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "bureau@test.com")
        assert user is not None
        assert user.role == UserRole.BUREAU  # inchangé — la synchro ne reclasse pas
        assert _count(app, Membership) == 1
        assert mail_captures == []  # pas de compte créé → pas de notification

    def test_dedup_by_item_id_second_run_imports_nothing(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Dédup par ``helloasso_item_id`` (hotfix R5) : re-run → 0 création."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(
                9001,
                _item(501, 1000, name=SUPPORTER_NAME, user=SUPPORTER_USER),
                _item(502, 2000, name=ACTIVE_NAME, user=SUPPORTER_USER),
            )
        )

        assert _run_sync(app) == 2
        assert _run_sync(app) == 0
        assert _count(app, Membership) == 2
        assert _count(app, User) == 1  # même email bénéficiaire → un seul compte

    def test_watermark_advances_on_supporter_import(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Non-régression P2b R6 : le watermark avance sur un run soutien."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(_order(9001, _item(501, name=SUPPORTER_NAME)))

        _run_sync(app)

        last_order_date, updated_at = _sync_state_row(app)
        assert last_order_date == ORDER_DAY
        assert updated_at is not None


class TestBureauNotification:
    """Notification bureau enrichie du rôle suggéré (R3)."""

    def test_notification_includes_suggested_role(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Compte soutien créé → email au bureau mentionnant « Membre soutien »."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, name=SUPPORTER_NAME, user=SUPPORTER_USER))
        )

        _run_sync(app)

        assert len(mail_captures) == 1
        to_email, subject, body = mail_captures[0]
        assert to_email == "bureau@test.com"
        assert "Nouveau membre à qualifier" in subject
        assert "Membre soutien" in body

    def test_notification_for_active_says_member_actif(
        self,
        app: Flask,
        bureau_user,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        mail_captures: list[tuple[str, str, str]],
    ) -> None:
        """Compte actif créé → email au bureau mentionnant « Membre actif »."""
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, name=ACTIVE_NAME, user=SUPPORTER_USER))
        )

        _run_sync(app)

        assert len(mail_captures) == 1
        assert "Membre actif" in mail_captures[0][2]


# ---------------------------------------------------------------------------
# R3/R7 — commande ambiguë : skip total (actif ET soutien) + persistance
# ---------------------------------------------------------------------------


class TestAmbiguousOrderSinglePath:
    """La garde hotfix R4 couvre désormais tous les items adhérents."""

    def test_mixed_active_supporter_order_skipped_and_persisted(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """2 bénéficiaires sans email (mélange actif/soutien) → skip total +
        warning + les DEUX items persistés en ``helloasso_pending_items``."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(
                    7201,
                    2000,
                    name=ACTIVE_NAME,
                    user={"firstName": "Claire", "lastName": "Double"},
                ),
                _item(
                    7202,
                    1000,
                    name=SUPPORTER_NAME,
                    user={"firstName": "Louis", "lastName": "Double"},
                ),
                payer_email="payeur.double@exemple.fr",
            ),
            _order(9102, _item(7203, name=ACTIVE_NAME), payer_email="seul@exemple.fr"),
        )

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        # Le run continue : seule la commande suivante est importée.
        assert created == 1
        assert _count(app, User) == 1
        assert _query_user(app, "payeur.double@exemple.fr") is None
        assert any("9101" in m and "2 items" in m for m in _warnings(caplog))
        # R7 : les deux items skippés sont persistés (raison ambiguë).
        pending = _pending_items(app)
        assert {p.helloasso_item_id for p in pending} == {7201, 7202}
        assert all(p.reason == HelloAssoPendingReason.AMBIGUOUS_ORDER for p in pending)
        assert all(p.status == HelloAssoPendingStatus.PENDING for p in pending)
        # Noms du bénéficiaire (item.user), montant et commande conservés.
        by_item = {p.helloasso_item_id: p for p in pending}
        assert by_item[7201].first_name == "Claire"
        assert by_item[7201].last_name == "Double"
        assert by_item[7201].amount == Decimal("20.00")
        assert by_item[7201].helloasso_order_id == "9101"
        assert by_item[7201].order_date == ORDER_DAY
        assert by_item[7202].item_name == SUPPORTER_NAME

    def test_pending_persisted_once_across_reruns(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Dédup ``helloasso_item_id`` sur la table pending : re-run → pas de doublon."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(7201, user={"firstName": "Alice", "lastName": "Double"}),
                _item(7202, user={"firstName": "Bob", "lastName": "Double"}),
                payer_email="payeur.double@exemple.fr",
            )
        )

        _run_sync(app)
        _run_sync(app)

        pending = _pending_items(app)
        assert {p.helloasso_item_id for p in pending} == {7201, 7202}
        assert len(pending) == 2


class TestSkippedItemPersistence:
    """R7 : email absent / item malformé → warning + persistance pending."""

    def test_item_without_any_email_persisted_as_malformed(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Ni ``user.email`` ni ``payer.email`` → skip nommé + ligne pending."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(7201, user={"firstName": "Anonyme", "lastName": "Test"}),
                payer_email=None,
            ),
            _order(9102, _item(7202), payer_email="seul@exemple.fr"),
        )

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1  # le run continue sur la commande suivante
        assert any("9101" in m and "7201" in m for m in _warnings(caplog))
        (pending,) = _pending_items(app)
        assert pending.helloasso_item_id == 7201
        assert pending.reason == HelloAssoPendingReason.MALFORMED
        assert pending.status == HelloAssoPendingStatus.PENDING
        assert pending.first_name == "Anonyme"

    def test_malformed_item_persisted_and_run_survives(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Item malformé (email > 254 caractères → échec d'insert) : savepoint,
        warning, ligne pending (raison ``malformed``), run intact."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(
                    7201,
                    user={
                        "email": "trop-long-" + "x" * 300 + "@exemple.fr",
                        "firstName": "Malformé",
                        "lastName": "Test",
                    },
                ),
            ),
            _order(9102, _item(7202), payer_email="seul@exemple.fr"),
        )

        created = _run_sync(app)

        assert created == 1
        assert _query_user(app, "seul@exemple.fr") is not None
        (pending,) = _pending_items(app)
        assert pending.helloasso_item_id == 7201
        assert pending.reason == HelloAssoPendingReason.MALFORMED
        assert pending.first_name == "Malformé"


# ---------------------------------------------------------------------------
# Non-régression P2b — classification par patterns (comportements inchangés)
# ---------------------------------------------------------------------------


class TestClassification:
    """Substring insensible à la casse ; défauts sûrs → tout membre actif."""

    def test_case_insensitive_substring_routes_to_soutien(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Pattern « Soutien » (majuscules) capture « membre de soutien 2027 »."""
        _seed_settings(app, supporter_patterns='["Soutien"]')
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, name="membre de soutien 2027", user=SUPPORTER_USER))
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "soutien@exemple.fr")
        assert user is not None
        assert user.role == UserRole.SOUTIEN

    def test_non_matching_name_stays_member(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Nom sans pattern → rôle membre actif."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(_order(9001, _item(501, name=ACTIVE_NAME)))

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "payeur@exemple.fr")
        assert user is not None
        assert user.role == UserRole.MEMBER

    def test_empty_patterns_make_everyone_member(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Patterns « [] » (défaut) → tout ACTIF, même avec « soutien » au nom."""
        _seed_settings(app, supporter_patterns="[]")
        helloasso_orders_api.page = _page(
            _order(9001, _item(501, name=SUPPORTER_NAME, user=SUPPORTER_USER))
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "soutien@exemple.fr")
        assert user is not None
        assert user.role == UserRole.MEMBER

    def test_unreadable_patterns_warn_and_make_everyone_member(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """JSON illisible → warning loggé + tout actif (aucun crash)."""
        _seed_settings(app, supporter_patterns="pas-du-json{")
        helloasso_orders_api.page = _page(_order(9001, _item(501, name=SUPPORTER_NAME)))

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "payeur@exemple.fr")
        assert user is not None
        assert user.role == UserRole.MEMBER
        assert any(
            record.levelno >= logging.WARNING and "supporter_patterns" in record.getMessage()
            for record in caplog.records
        )

    def test_missing_name_with_patterns_warns_and_stays_member(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Item sans ``name`` + patterns configurés → actif + warning (défensif)."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(_order(9001, _item(501)))  # pas de champ name

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "payeur@exemple.fr")
        assert user is not None
        assert user.role == UserRole.MEMBER
        assert any(
            record.levelno >= logging.WARNING and "sans nom" in record.getMessage()
            for record in caplog.records
        )


# ---------------------------------------------------------------------------
# Non-régression P2b — priorité from_date (R7 old / MD-3)
# ---------------------------------------------------------------------------


class TestStartDatePriority:
    """Les réglages portail (start_date) priment sur le flag env (décision 2-a)."""

    def test_settings_start_date_beats_env_flag(
        self,
        app: Flask,
        helloasso_token_api: None,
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
        helloasso_token_api: None,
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
        helloasso_token_api: None,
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
# Non-régression P2b — modèle réglages (R3 old) + tâche (R8 old)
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


class TestTaskActivation:
    """``sync_enabled=False`` → skip propre, 0 appel API ; pas de ligne → activé."""

    def test_disabled_settings_skip_with_zero_api_calls(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
        helloasso_token_api: list[str],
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
        assert helloasso_token_api == []
        assert helloasso_orders_api.calls == []

    def test_no_settings_row_keeps_sync_enabled(
        self,
        app: Flask,
        monkeypatch: pytest.MonkeyPatch,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Rétrocompatibilité : aucune ligne settings → la synchro tourne."""
        from app.tasks.helloasso_sync import sync_helloasso

        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_ID", CLIENT_ID)
        monkeypatch.setitem(app.config, "HELLOASSO_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setitem(app.config, "HELLOASSO_ORGANIZATION_SLUG", ORG_SLUG)
        helloasso_orders_api.page = _page(_order(9001, _item(501, name=ACTIVE_NAME)))

        with app.test_request_context():
            result = sync_helloasso.run()

        assert result == "imported 1 new membership(s), 0 donation(s)"
        assert _count(app, Membership) == 1
