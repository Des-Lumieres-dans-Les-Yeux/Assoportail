"""Unit tests — LinkedIn OAuth : choix de la page quand le compte administre
plusieurs pages.

httpx est mocké À LA FRONTIÈRE HTTP (fixture ``linkedin_api`` : monkeypatch de
``httpx.post`` / ``httpx.get``) — aucun appel réseau, réponses servies depuis
le stub. Le reste réutilise l'infrastructure existante : fixtures ``app`` /
``bureau_client`` du conftest global, assertions DB via ``app.app_context()``
et ``decrypt_token`` (clé Fernet de test de TestingConfig).

Contrat : specs/2026-12-08-linkedin-choix-page.md.
"""

from __future__ import annotations

import dataclasses
import re

import httpx
import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import func
from werkzeug.test import TestResponse

from app.extensions import db as _db
from app.models.social import SocialAccount, SocialPlatform
from app.services.gmail import decrypt_token

# ---------------------------------------------------------------------------
# Constantes du stub LinkedIn
# ---------------------------------------------------------------------------

STATE = "state-test-001"
CODE = "code-test-001"
ACCESS_TOKEN = "jeton-acces-TEST-ne-fuit-jamais"
REFRESH_TOKEN = "jeton-refresh-TEST-ne-fuit-jamais"

ORG_A = "urn:li:organization:111"
ORG_B = "urn:li:organization:222"
NAME_A = "Pinball Nord"
NAME_B = "Flipper Sud"

CALLBACK_URL = "/social/accounts/linkedin/oauth/callback"
SELECT_URL = "/social/accounts/linkedin/select-page"
ACCOUNTS_URL = "/social/accounts"

_ORG_RE = re.compile(r"^https://api\.linkedin\.com/rest/organizations/(\d+)$")


@dataclasses.dataclass
class LinkedinApiStub:
    """Réponses servies par le faux httpx (frontière LinkedIn).

    Attributes:
        elements: Corps ``elements`` de organizationAcls.
        paging_total: ``paging.total`` ; None → clé paging absente.
        org_names: id d'org → localizedName ; id absent → le fetch nom répond 500.
        calls: Journal (méthode, url) de chaque appel sortant.
    """

    elements: list[dict[str, str]] = dataclasses.field(default_factory=list)
    paging_total: int | None = None
    org_names: dict[str, str] = dataclasses.field(default_factory=dict)
    calls: list[tuple[str, str]] = dataclasses.field(default_factory=list)


@pytest.fixture
def linkedin_api(monkeypatch: pytest.MonkeyPatch) -> LinkedinApiStub:
    """Mocker httpx à la frontière LinkedIn : post (token) + get (acls, orgs)."""
    stub = LinkedinApiStub()

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        stub.calls.append(("POST", url))
        if url == "https://www.linkedin.com/oauth/v2/accessToken":
            return httpx.Response(
                200,
                json={"access_token": ACCESS_TOKEN, "refresh_token": REFRESH_TOKEN},
                request=httpx.Request("POST", url),
            )
        raise AssertionError(f"POST inattendu vers {url}")

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        stub.calls.append(("GET", url))
        request = httpx.Request("GET", url)
        if url == "https://api.linkedin.com/rest/organizationAcls":
            payload: dict[str, object] = {"elements": stub.elements}
            if stub.paging_total is not None:
                payload["paging"] = {
                    "count": len(stub.elements),
                    "start": 0,
                    "total": stub.paging_total,
                }
            return httpx.Response(200, json=payload, request=request)
        match = _ORG_RE.match(url)
        if match:
            name = stub.org_names.get(match.group(1))
            if name is None:
                return httpx.Response(500, request=request)
            return httpx.Response(200, json={"localizedName": name}, request=request)
        raise AssertionError(f"GET inattendu vers {url}")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "get", fake_get)
    return stub


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_callback(client: FlaskClient) -> TestResponse:
    """Déclencher le callback OAuth avec un state de session valide."""
    with client.session_transaction() as sess:
        sess["linkedin_oauth_state"] = STATE
    return client.get(CALLBACK_URL, query_string={"code": CODE, "state": STATE})


def _linkedin_account_count(app: Flask) -> int:
    """Nombre de lignes SocialAccount LinkedIn en base."""
    with app.app_context():
        return _db.session.execute(
            _db.select(func.count())
            .select_from(SocialAccount)
            .where(SocialAccount.platform == SocialPlatform.LINKEDIN.value)
        ).scalar_one()


@dataclasses.dataclass(frozen=True)
class AccountSnapshot:
    """Snapshot détaché-safe d'une ligne LinkedIn (credentials déchiffrés)."""

    display_name: str
    creds: dict[str, object]


def _linkedin_account_snapshot(app: Flask) -> AccountSnapshot | None:
    """La ligne LinkedIn en base (None si absente), credentials déchiffrés."""
    with app.app_context():
        account = _db.session.execute(
            _db.select(SocialAccount).where(SocialAccount.platform == SocialPlatform.LINKEDIN.value)
        ).scalar_one_or_none()
        if account is None:
            return None
        return AccountSnapshot(
            display_name=account.display_name,
            creds=decrypt_token(account.credentials_encrypted),
        )


def _present_two_orgs(stub: LinkedinApiStub) -> None:
    """Configurer le stub : deux orgs administrées, noms réels connus."""
    stub.elements = [{"organization": ORG_A}, {"organization": ORG_B}]
    stub.org_names = {"111": NAME_A, "222": NAME_B}


# ---------------------------------------------------------------------------
# §4/§5 — Plusieurs pages : choix utilisateur
# ---------------------------------------------------------------------------


class TestLinkedinChoicePage:
    """Compte LinkedIn administrant ≥2 pages : page de choix obligatoire."""

    def test_two_orgs_callback_redirects_to_choice_page(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Callback 2 orgs → redirect vers la page de choix, pas de save direct."""
        _present_two_orgs(linkedin_api)
        response = _run_callback(bureau_client)
        assert response.status_code == 302
        assert response.headers["Location"].endswith(SELECT_URL)

    def test_choice_page_lists_both_real_names(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """GET choix affiche LES DEUX noms réels (localizedName), pas d'ids bruts."""
        _present_two_orgs(linkedin_api)
        _run_callback(bureau_client)
        page = bureau_client.get(SELECT_URL)
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert NAME_A in html
        assert NAME_B in html

    def test_no_account_written_before_choice(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Aucun compte créé avant le choix : la table reste vide au GET."""
        _present_two_orgs(linkedin_api)
        response = _run_callback(bureau_client)
        # Le flux doit bien arriver à la page de choix (pas de save direct).
        assert response.headers["Location"].endswith(SELECT_URL)
        bureau_client.get(SELECT_URL)
        assert _linkedin_account_count(app) == 0

    def test_token_never_in_html_or_urls(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Le jeton en clair n'apparaît ni dans les URLs ni dans le HTML du choix."""
        _present_two_orgs(linkedin_api)
        response = _run_callback(bureau_client)
        location = response.headers["Location"]
        assert ACCESS_TOKEN not in location
        assert REFRESH_TOKEN not in location
        page = bureau_client.get(SELECT_URL)
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert ACCESS_TOKEN not in html
        assert REFRESH_TOKEN not in html

    def test_org_name_fetch_failure_falls_back_to_id(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Fetch localizedName KO pour une org → fallback « Organisation {id} »."""
        stub = linkedin_api
        stub.elements = [{"organization": ORG_A}, {"organization": ORG_B}]
        stub.org_names = {"222": NAME_B}  # 111 absent → le stub répond 500
        _run_callback(bureau_client)
        page = bureau_client.get(SELECT_URL)
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert NAME_B in html
        assert "Organisation 111" in html

    def test_post_unpresented_org_returns_400_without_write(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """POST avec une org jamais présentée → 400, aucune écriture en base."""
        _present_two_orgs(linkedin_api)
        _run_callback(bureau_client)
        bureau_client.get(SELECT_URL)
        response = bureau_client.post(SELECT_URL, data={"org_id": "999"})
        assert response.status_code == 400
        assert _linkedin_account_count(app) == 0

    def test_post_valid_org_saves_choice(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """POST valide → creds contiennent l'org choisie + display_name = nom réel."""
        _present_two_orgs(linkedin_api)
        _run_callback(bureau_client)
        bureau_client.get(SELECT_URL)
        response = bureau_client.post(SELECT_URL, data={"org_id": "222"})
        assert response.status_code == 302
        assert response.headers["Location"].endswith(ACCOUNTS_URL)
        snapshot = _linkedin_account_snapshot(app)
        assert snapshot is not None
        assert snapshot.display_name == NAME_B
        assert snapshot.creds["organization_id"] == "222"
        assert snapshot.creds["access_token"] == ACCESS_TOKEN
        assert snapshot.creds["refresh_token"] == REFRESH_TOKEN
        assert _linkedin_account_count(app) == 1

    def test_confirmation_flash_unchanged(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Flash « Page LinkedIn « NOM » connectée. » inchangé après le choix."""
        _present_two_orgs(linkedin_api)
        _run_callback(bureau_client)
        bureau_client.get(SELECT_URL)
        response = bureau_client.post(SELECT_URL, data={"org_id": "222"}, follow_redirects=True)
        assert response.status_code == 200
        assert f"Page LinkedIn « {NAME_B} » connectée." in response.get_data(as_text=True)

    def test_stash_popped_after_choice(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """Stash session popé à l'usage : un second POST → 400, rien n'écrase le choix."""
        _present_two_orgs(linkedin_api)
        _run_callback(bureau_client)
        bureau_client.get(SELECT_URL)
        bureau_client.post(SELECT_URL, data={"org_id": "222"})
        second = bureau_client.post(SELECT_URL, data={"org_id": "111"})
        assert second.status_code == 400
        snapshot = _linkedin_account_snapshot(app)
        assert snapshot is not None
        assert snapshot.creds["organization_id"] == "222"
        assert _linkedin_account_count(app) == 1


# ---------------------------------------------------------------------------
# §2/§3 — Flux existants inchangés (tests de caractérisation)
# ---------------------------------------------------------------------------


class TestLinkedinUnchangedFlows:
    """1 org et 0 org : comportement existant préservé à l'identique."""

    def test_single_org_saves_directly_without_choice_page(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """1 org → sauvegarde directe, aucune page intermédiaire."""
        linkedin_api.elements = [{"organization": ORG_A}]
        linkedin_api.org_names = {"111": NAME_A}
        response = _run_callback(bureau_client)
        assert response.status_code == 302
        assert "select-page" not in response.headers["Location"]
        assert response.headers["Location"].endswith(ACCOUNTS_URL)
        snapshot = _linkedin_account_snapshot(app)
        assert snapshot is not None
        assert snapshot.display_name == NAME_A
        assert snapshot.creds["organization_id"] == "111"
        assert _linkedin_account_count(app) == 1

    def test_zero_orgs_shows_current_error_message(
        self, app: Flask, bureau_client: FlaskClient, linkedin_api: LinkedinApiStub
    ) -> None:
        """0 org → flash d'erreur existant, aucune écriture."""
        linkedin_api.elements = []
        response = _run_callback(bureau_client)
        assert response.status_code == 302
        page = bureau_client.get(response.headers["Location"])
        html = page.get_data(as_text=True)
        assert "Aucune page LinkedIn administrée par ce compte." in html
        assert _linkedin_account_count(app) == 0


# ---------------------------------------------------------------------------
# §1 — Pagination au-delà de la première page
# ---------------------------------------------------------------------------


class TestLinkedinPagination:
    """paging.total > 50 : première page traitée + warning loggé (sans jeton)."""

    def test_pagination_over_50_warns_and_processes_first_page(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        linkedin_api: LinkedinApiStub,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """total > 50 → warning, première page seule fetchée, choix affiché."""
        _present_two_orgs(linkedin_api)
        linkedin_api.paging_total = 120
        with caplog.at_level("WARNING"):
            _run_callback(bureau_client)
        warnings = [
            record
            for record in caplog.records
            if record.levelname == "WARNING" and record.name == "app.blueprints.social.routes"
        ]
        assert warnings, "un warning doit signaler paging.total > 50"
        # Première page seule : un seul appel organizationAcls, pas de fetch page 2.
        acls_calls = [c for c in linkedin_api.calls if c[1].endswith("organizationAcls")]
        assert len(acls_calls) == 1
        html = bureau_client.get(SELECT_URL).get_data(as_text=True)
        assert NAME_A in html
        assert NAME_B in html
        # Sécurité : aucun jeton dans les logs ajoutés.
        assert ACCESS_TOKEN not in caplog.text
        assert REFRESH_TOKEN not in caplog.text
