"""Unit tests — Hotfix synchro HelloAsso (2026-12-10) : email optionnel + dédup item.

Contrat : specs/2026-12-10-helloasso-hotfix-sync.md (R1 à R5), remis à jour
par specs/2026-12-10-rbac-soutiens.md R3 (chemin UNIQUE — la branche
« soutien sans compte » ``helloasso_supporters`` est remplacée : tout item
Membership/Processed monte un compte + une Membership, rôle déduit des
motifs) :
  - R1 : ``HelloAssoItemUser.email`` / ``HelloAssoPayer.email`` optionnels
    (HelloAsso v5 ne renvoie pas l'email du bénéficiaire sur l'endpoint
    orders — constat prod 2026-12-10) ;
  - R2 : résolution d'email bénéficiaire → payeur ; les deux absents → item
    non importé + warning explicite (ids commande + item), le run continue ;
  - R3 (RBAC 2026-12-10) : soutien SANS email identifiable → item non
    importé (warning) et persisté pour qualification bureau (R7 RBAC —
    couvert dans ``test_rbac_soutien_sync.py``) ; le run continue ;
  - R4 : commande à ≥ 2 items adhérents (actifs ET soutien — chemin unique)
    dont au moins un sans ``user.email`` → skip ENTIER de la commande +
    warning ;
  - R5 : dédup par ``helloasso_item_id`` (et non plus par commande),
    renseigné à la création.

Données FICTIVES uniquement (repo open source — aucun id/nom/email réel de
prod dans les fixtures). httpx mocké À LA FRONTIÈRE HTTP (même pattern que
``tests/unit/test_rbac_soutien_sync.py``) — **aucun appel réseau**.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator

import httpx
import pytest
from flask import Flask

from app.extensions import db as _db
from app.models.helloasso import HelloAssoPendingItem, HelloAssoPendingReason, HelloAssoSettings
from app.models.member import Membership
from app.models.user import User, UserRole
from app.services.helloasso import (
    HelloAssoItemUser,
    HelloAssoPayer,
    sync_helloasso_memberships,
)

# ---------------------------------------------------------------------------
# Constantes — credentials et données factices (jamais réelles)
# ---------------------------------------------------------------------------

CLIENT_ID = "client-id-TEST"
CLIENT_SECRET = "client-secret-TEST"
ORG_SLUG = "asso-test"

ACCESS_TOKEN = "jeton-acces-TEST"

ORDER_DATE = "2026-12-01T10:00:00+00:00"

# Bénéficiaires fictifs d'une commande à deux adhérents distincts.
USER_A = {"email": "benef.a@exemple.fr", "firstName": "Alice", "lastName": "Double"}
USER_B = {"email": "benef.b@exemple.fr", "firstName": "Bob", "lastName": "Double"}
USER_SANS_EMAIL = {"firstName": "Jean", "lastName": "TEST"}


# ---------------------------------------------------------------------------
# Pages de commandes HelloAsso (fixtures de réponse API — données fictives)
# ---------------------------------------------------------------------------


def _item(item_id: int, *, name: str | None = None, user: dict | None = None) -> dict:
    """Un item Membership/Processed ; ``user`` sans email si non précisé."""
    item: dict = {"id": item_id, "amount": 2000, "state": "Processed", "type": "Membership"}
    if name is not None:
        item["name"] = name
    if user is not None:
        item["user"] = user
    return item


def _order(
    order_id: int,
    *items: dict,
    payer_email: str | None = "payeur@exemple.fr",
    order_date: str = ORDER_DATE,
) -> dict:
    """Une commande ; ``payer_email=None`` → payer SANS email (cas prod R1/R2)."""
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
def helloasso_token_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mocker ``httpx.post`` (endpoint de token) : client_credentials réussi."""

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        payload = {
            "token_type": "Bearer",
            "expires_in": 1800,
            "access_token": ACCESS_TOKEN,
            "refresh_token": "jeton-refresh-TEST",
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)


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
# Helpers
# ---------------------------------------------------------------------------


def _seed_settings(app: Flask, **fields: object) -> None:
    """Insérer la ligne unique ``helloasso_settings`` (id=1)."""
    with app.app_context():
        _db.session.add(HelloAssoSettings(id=1, **fields))
        _db.session.commit()


def _memberships(app: Flask) -> list[Membership]:
    """Toutes les lignes ``memberships``."""
    with app.app_context():
        return list(_db.session.scalars(_db.select(Membership)))


def _pending(app: Flask) -> list[HelloAssoPendingItem]:
    """Toutes les lignes ``helloasso_pending_items`` (R7 RBAC)."""
    with app.app_context():
        return list(_db.session.scalars(_db.select(HelloAssoPendingItem)))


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
# R1 — les modèles pydantic acceptent un email absent
# ---------------------------------------------------------------------------


class TestOptionalEmailModels:
    """``email`` optionnel sur ``HelloAssoItemUser`` et ``HelloAssoPayer``."""

    def test_item_user_parses_without_email(self) -> None:
        """Item user sans ``email`` (forme prod constatée) → parse, email None."""
        user = HelloAssoItemUser.model_validate({"firstName": "Jean", "lastName": "TEST"})
        assert user.email is None
        assert user.first_name == "Jean"
        assert user.last_name == "TEST"

    def test_payer_parses_without_email(self) -> None:
        """Payer sans ``email`` (défensif R1) → parse, email None."""
        payer = HelloAssoPayer.model_validate({"firstName": "Paul", "lastName": "TEST"})
        assert payer.email is None
        assert payer.first_name == "Paul"


# ---------------------------------------------------------------------------
# R2 — résolution d'email : bénéficiaire sinon payeur ; absents → skip + warning
# ---------------------------------------------------------------------------


class TestEmailResolution:
    """Chaîne ``item.user.email`` → ``order.payer.email`` → skip nommé."""

    def test_active_item_without_user_email_uses_payer_email(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Item actif sans ``user.email`` → compte au nom du BÉNÉFICIAIRE avec
        l'email du PAYEUR (is_active=False), Membership dédup item_id renseigné."""
        helloasso_orders_api.page = _page(
            _order(9101, _item(7201, user=USER_SANS_EMAIL), payer_email="payeur@exemple.fr")
        )

        created = _run_sync(app)

        assert created == 1
        user = _query_user(app, "payeur@exemple.fr")
        assert user is not None
        assert user.is_active is False
        assert user.role == UserRole.MEMBER
        # Nom du bénéficiaire (item.user), email du payeur (R2).
        assert user.first_name == "Jean"
        assert user.last_name == "TEST"
        (membership,) = _memberships(app)
        assert membership.helloasso_item_id == 7201
        assert membership.helloasso_order_id == "9101"

    def test_item_without_any_email_is_skipped_with_warning(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Ni ``user.email`` ni ``payer.email`` → item non importé, warning
        explicite (ids commande + item), le run continue sur la commande suivante."""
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

        # Le run continue : seule la commande suivante est importée.
        assert created == 1
        assert _query_user(app, "seul@exemple.fr") is not None
        assert _count(app, User) == 1
        assert _count(app, Membership) == 1
        # Warning nommé avec les DEUX ids (commande + item).
        assert any("9101" in m and "7201" in m for m in _warnings(caplog))

    def test_supporter_without_any_email_is_skipped_with_warning(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """R3 (RBAC 2026-12-10 — chemin unique) : soutien sans email
        identifiable → non importé (warning nommé) et persisté pour
        qualification bureau (R7) ; le run continue sur la commande suivante."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(
                    7201,
                    name="Membre de soutien TEST 2027",
                    user={"firstName": "Anonyme", "lastName": "Test"},
                ),
                payer_email=None,
            ),
            _order(
                9102,
                _item(7202, name="Membre de soutien TEST 2027"),
                payer_email="payeur.soutien@exemple.fr",
            ),
        )

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        # Le run continue : le second item (email payeur) monte un compte.
        assert created == 1
        assert any("9101" in m and "7201" in m for m in _warnings(caplog))
        # R7 : l'item skippé est persisté pour le panel de qualification.
        (pending,) = _pending(app)
        assert pending.helloasso_item_id == 7201
        assert pending.reason == HelloAssoPendingReason.MALFORMED


# ---------------------------------------------------------------------------
# R4 — protection multi-bénéficiaires du chemin actif
# ---------------------------------------------------------------------------


class TestMultiBeneficiaryGuard:
    """≥ 2 items adhérents sans ``user.email`` distinguable → commande entière skippee.

    RBAC 2026-12-10 R3 : la garde couvre TOUT les items Membership/Processed
    de la commande (actifs ET soutien — chemin unique).
    """

    def test_two_active_items_without_user_emails_skip_whole_order(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Commande à 2 adhérents distincts sans email → 0 import partiel,
        warning (order id + nombre d'items), commande suivante importée."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(7201, user={"firstName": "Alice", "lastName": "Double"}),
                _item(7202, user={"firstName": "Bob", "lastName": "Double"}),
                payer_email="payeur.double@exemple.fr",
            ),
            _order(9102, _item(7203), payer_email="seul@exemple.fr"),
        )

        with caplog.at_level(logging.WARNING, logger="app.services.helloasso"):
            created = _run_sync(app)

        assert created == 1
        assert _count(app, Membership) == 1
        (membership,) = _memberships(app)
        assert membership.helloasso_item_id == 7203
        # Aucun compte, aucun import partiel de la commande ambiguë.
        assert _query_user(app, "payeur.double@exemple.fr") is None
        assert _count(app, User) == 1
        # Warning nommé : order id + nombre d'items.
        assert any("9101" in m and "2 items" in m for m in _warnings(caplog))

    def test_two_active_items_with_user_emails_import_both(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Tous les items ont un ``user.email`` distinct → import normal par item."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(7201, user=USER_A),
                _item(7202, user=USER_B),
                payer_email="payeur.double@exemple.fr",
            )
        )

        created = _run_sync(app)

        assert created == 2
        assert _count(app, Membership) == 2
        assert _count(app, User) == 2
        assert {m.helloasso_item_id for m in _memberships(app)} == {7201, 7202}
        assert _query_user(app, "benef.a@exemple.fr") is not None
        assert _query_user(app, "benef.b@exemple.fr") is not None


# ---------------------------------------------------------------------------
# R5 — dédup par helloasso_item_id
# ---------------------------------------------------------------------------


class TestItemIdDedup:
    """Le re-run sur le même payload n'importe rien (dédup par item)."""

    def test_rerun_same_payload_imports_nothing_new(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Deux adhérents importés, re-run identique → 0 nouveau, aucun doublon."""
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(7201, user=USER_A),
                _item(7202, user=USER_B),
                payer_email="payeur.double@exemple.fr",
            )
        )

        assert _run_sync(app) == 2
        assert _run_sync(app) == 0

        assert _count(app, Membership) == 2
        assert _count(app, User) == 2
        assert {m.helloasso_item_id for m in _memberships(app)} == {7201, 7202}


# ---------------------------------------------------------------------------
# R3 (RBAC 2026-12-10) — soutien : email du payeur en repli, chemin unique
# ---------------------------------------------------------------------------


class TestSupporterEmailFallback:
    """Soutien sans ``user.email`` → compte au nom du BÉNÉFICIAIRE avec
    l'email du payeur, rôle soutien (chemin unique — RBAC R3)."""

    def test_supporter_without_user_email_uses_payer_email(
        self,
        app: Flask,
        helloasso_token_api: None,
        helloasso_orders_api: HelloAssoOrdersStub,
    ) -> None:
        """Compte + Membership créés (rôle soutien), email du payeur (R2),
        noms du bénéficiaire (R3 hotfix) — plus de table dédiée."""
        _seed_settings(app, supporter_patterns='["soutien"]')
        helloasso_orders_api.page = _page(
            _order(
                9101,
                _item(
                    7201,
                    name="Membre de soutien TEST 2027",
                    user={"firstName": "Sacha", "lastName": "Soutien"},
                ),
                payer_email="payeur.soutien@exemple.fr",
            )
        )

        created = _run_sync(app)

        assert created == 1  # chemin unique : le soutien monte une adhésion
        user = _query_user(app, "payeur.soutien@exemple.fr")
        assert user is not None
        assert user.role == UserRole.SOUTIEN
        assert user.is_active is False
        assert user.first_name == "Sacha"  # noms du bénéficiaire (item.user)
        assert user.last_name == "Soutien"
        (membership,) = _memberships(app)
        assert membership.helloasso_item_id == 7201
        assert membership.user_id == user.id
