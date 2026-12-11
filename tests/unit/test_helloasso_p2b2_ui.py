"""Unit tests — HelloAsso P2b-2 : UI portail (soutiens + réglages).

Contrat : specs/2026-12-09-helloasso-p2b-soutiens.md §2 (R1 à R5), section
« Soutiens » REMPLACÉE par specs/2026-12-10-rbac-soutiens.md R4 (choix 4a) :
  - R1 : ``/members/soutiens`` — liste des USERS à rôle ``soutien``
    (ordre desc par création) + leur dernière adhésion ; badge compte
    « Actif » / « En attente », badge « Expiré » (bg-secondary), montant au
    format français (« 20,00 € », maquettes 01/02 validées) ;
  - R2 : état vide (0 soutien) avec renvoi vers les réglages (maquette 02) ;
  - R3 : ``/members/helloasso/parametres`` GET+POST bureau uniquement —
    ``sync_enabled``, ``supporter_patterns`` (liste JSON), ``start_date``
    nullable, watermark en lecture seule ; AUCUN champ credential (décision 2-a) ;
    + point d'entrée « Qualification HelloAsso » (RBAC R7) ;
  - R4 : bouton « Soutiens » sur la liste des membres ;
  - R5 : garde bureau identique aux autres routes bureau (``bureau_required``).

Données factices uniquement ; aucun appel réseau (pas de synchro ici).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.helloasso import HelloAssoSettings, HelloAssoSyncState
from app.models.member import Membership, MembershipSource
from app.models.user import User, UserRole
from tests.conftest import UserInfo

TODAY = date.today()


# ---------------------------------------------------------------------------
# Helpers de seed (données factices)
# ---------------------------------------------------------------------------


def _make_soutien(
    app: Flask,
    *,
    email: str,
    first_name: str,
    last_name: str,
    role: UserRole = UserRole.SOUTIEN,
    is_active: bool = True,
    created_at: datetime | None = None,
    amount: str | None = None,
    expires_at: date | None = None,
    order_id: str | None = None,
) -> int:
    """Insère un user (+ adhésion HelloAsso optionnelle) ; renvoie son id."""
    with app.app_context():
        user = User(
            email=email,
            first_name=first_name,
            last_name=last_name,
            role=role,
            is_active=is_active,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        if created_at is not None:
            user.created_at = created_at
        _db.session.add(user)
        _db.session.flush()
        if amount is not None and expires_at is not None:
            _db.session.add(
                Membership(
                    user_id=user.id,
                    source=MembershipSource.HELLOASSO,
                    amount=Decimal(amount),
                    started_at=expires_at - timedelta(days=365),
                    expires_at=expires_at,
                    helloasso_order_id=order_id,
                    is_pending=False,
                )
            )
        _db.session.commit()
        return user.id


def _make_settings(
    app: Flask,
    *,
    sync_enabled: bool = True,
    patterns: str = "[]",
    start_date: date | None = None,
    updated_at: datetime | None = None,
) -> None:
    with app.app_context():
        row = HelloAssoSettings(
            id=1,
            sync_enabled=sync_enabled,
            supporter_patterns=patterns,
            start_date=start_date,
        )
        if updated_at is not None:
            row.updated_at = updated_at
        _db.session.add(row)
        _db.session.commit()


def _make_sync_state(app: Flask, last_order_date: date | None) -> None:
    with app.app_context():
        row = HelloAssoSyncState(id=1, last_order_date=last_order_date)
        _db.session.add(row)
        _db.session.commit()


def _get_settings(app: Flask) -> _SettingsSnapshot:
    with app.app_context():
        row = _db.session.get(HelloAssoSettings, 1)
        assert row is not None
        # Snapshot scalar — la session du test est fermée après le with.
        return _SettingsSnapshot(row)


class _SettingsSnapshot:
    """Copie des champs scalaires des réglages (session de test fermée)."""

    def __init__(self, row: HelloAssoSettings) -> None:
        self.sync_enabled = row.sync_enabled
        self.supporter_patterns = row.supporter_patterns
        self.start_date = row.start_date
        self.updated_at = row.updated_at


def _input_tag(body: str, element_id: str) -> str:
    """Renvoie la balise <input ...> portant l'id donné (pour vérifier checked)."""
    match = re.search(rf"<input[^>]*\bid=\"{element_id}\"[^>]*>", body)
    assert match is not None, f"input id={element_id} introuvable"
    return match.group(0)


# ---------------------------------------------------------------------------
# R1/R5 — Page « Soutiens » : accès bureau uniquement
# ---------------------------------------------------------------------------


class TestSoutiensAccess:
    def test_bureau_can_view_soutiens(self, bureau_client: FlaskClient) -> None:
        response = bureau_client.get("/members/soutiens")
        assert response.status_code == 200

    def test_member_cannot_view_soutiens(self, auth_client: FlaskClient) -> None:
        """Même refus (403) que les autres routes bureau (bureau_required)."""
        response = auth_client.get("/members/soutiens", follow_redirects=False)
        assert response.status_code == 403

    def test_unauthenticated_redirected(self, client: FlaskClient) -> None:
        response = client.get("/members/soutiens", follow_redirects=False)
        assert response.status_code in {301, 302}
        assert "/auth/login" in response.headers["Location"]


# ---------------------------------------------------------------------------
# R1 (RBAC 4a) — Liste des users à rôle soutien
# ---------------------------------------------------------------------------


class TestSoutiensList:
    def test_lists_soutien_users_with_membership(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Maquette 01 : nom, email (mailto), montant FR, n° commande, date."""
        _make_soutien(
            app,
            email="sophie.renaud@exemple.fr",
            first_name="Sophie",
            last_name="Renaud",
            amount="20.00",
            expires_at=date(2027, 12, 1),
            order_id="9001",
        )
        _make_soutien(
            app,
            email="karim.benali@exemple.fr",
            first_name="Karim",
            last_name="Benali",
            amount="15.00",
            expires_at=date(2027, 11, 28),
            order_id="8974",
        )
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "Sophie Renaud" in body
        assert "mailto:sophie.renaud@exemple.fr" in body
        assert "20,00 €" in body
        assert "Karim Benali" in body
        assert "mailto:karim.benali@exemple.fr" in body
        assert "15,00 €" in body
        assert "9001" in body
        assert "8974" in body
        assert "01/12/2027" in body  # validité au format français

    def test_only_soutien_role_listed(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo
    ) -> None:
        """Seuls les users ``role=soutien`` apparaissent (spec §3 point 6)."""
        _make_soutien(app, email="soutien.seul@exemple.fr", first_name="Sam", last_name="Soutin")
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "Sam Soutin" in body
        # Les autres rôles (fixture membre + bureau) ne sont pas listés.
        assert "Alice Dupont" not in body
        assert "Bob Martin" not in body

    def test_ordered_by_creation_desc(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Spec R4 : ordre desc par création du compte."""
        _make_soutien(
            app,
            email="ancien@exemple.fr",
            first_name="Ancien",
            last_name="Compte",
            created_at=datetime(2026, 11, 1, tzinfo=UTC),
        )
        _make_soutien(
            app,
            email="recent@exemple.fr",
            first_name="Récent",
            last_name="Compte",
            created_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        body = bureau_client.get("/members/soutiens").data.decode()
        assert body.index("Récent Compte") < body.index("Ancien Compte")

    def test_account_status_badges(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Maquette 01 : badge « Actif » (bg-success) / « En attente » (warning)."""
        _make_soutien(app, email="actif@exemple.fr", first_name="Sacha", last_name="Actif")
        _make_soutien(
            app,
            email="attente@exemple.fr",
            first_name="Karim",
            last_name="Benali",
            is_active=False,
        )
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "Actif" in body
        assert "bg-success" in body
        assert "En attente" in body
        assert "bg-warning" in body

    def test_expired_membership_badge(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Adhésion expirée → badge « Expiré » (bg-secondary), maquette 01."""
        _make_soutien(
            app,
            email="expire@exemple.fr",
            first_name="Claire",
            last_name="Voisin",
            amount="10.00",
            expires_at=TODAY - timedelta(days=1),
        )
        body = bureau_client.get("/members/soutiens").data.decode()
        assert body.count("Expiré") == 1
        assert "bg-secondary" in body

    def test_soutien_without_membership_renders(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Compte soutien sans adhésion (cas limite) → ligne rendue, pas de crash."""
        _make_soutien(app, email="sans@exemple.fr", first_name="Sans", last_name="Adhesion")
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "Sans Adhesion" in body

    def test_empty_state(self, bureau_client: FlaskClient) -> None:
        """Maquette 02 : état vide + renvoi vers les réglages."""
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "Aucun membre soutien pour l'instant" in body
        assert "Vérifier les motifs dans les réglages" in body
        assert "/members/helloasso/parametres" in body

    def test_header_and_footer(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_soutien(
            app, email="sophie.renaud@exemple.fr", first_name="Sophie", last_name="Renaud"
        )
        _make_sync_state(app, date(2026, 12, 1))
        body = bureau_client.get("/members/soutiens").data.decode()
        # R4 — boutons d'en-tête (maquette 01).
        assert "Réglages HelloAsso" in body
        assert "Retour aux membres" in body
        # Pied de page (maquette 01) — synchro + watermark.
        assert "toutes les 30 minutes" in body
        assert "01/12/2026" in body

    def test_watermark_footer_without_sync_state(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Soutiens seedés mais aucune ligne sync_state → ligne synchro sans date."""
        _make_soutien(
            app, email="sophie.renaud@exemple.fr", first_name="Sophie", last_name="Renaud"
        )
        body = bureau_client.get("/members/soutiens").data.decode()
        assert "toutes les 30 minutes" in body
        assert "dernière commande importée" not in body


# ---------------------------------------------------------------------------
# R3 — Réglages : accès bureau uniquement
# ---------------------------------------------------------------------------


class TestSettingsAccess:
    def test_bureau_can_view_settings(self, bureau_client: FlaskClient) -> None:
        response = bureau_client.get("/members/helloasso/parametres")
        assert response.status_code == 200

    def test_member_cannot_view_settings(self, auth_client: FlaskClient) -> None:
        response = auth_client.get("/members/helloasso/parametres", follow_redirects=False)
        assert response.status_code == 403

    def test_member_cannot_post_settings(self, auth_client: FlaskClient) -> None:
        response = auth_client.post(
            "/members/helloasso/parametres",
            data={"supporter_patterns": "x"},
            follow_redirects=False,
        )
        assert response.status_code == 403

    def test_unauthenticated_redirected(self, client: FlaskClient) -> None:
        response = client.get("/members/helloasso/parametres", follow_redirects=False)
        assert response.status_code in {301, 302}
        assert "/auth/login" in response.headers["Location"]


# ---------------------------------------------------------------------------
# R3 — Réglages : GET (valeurs par défaut, watermark, préremplissage)
# ---------------------------------------------------------------------------


class TestSettingsGet:
    def test_defaults(self, bureau_client: FlaskClient) -> None:
        body = bureau_client.get("/members/helloasso/parametres").data.decode()
        # Sync activée par défaut (switch coché).
        assert "checked" in _input_tag(body, "sync-enabled")
        # Motifs vides par défaut.
        textarea = re.search(r"<textarea[^>]*>(.*?)</textarea>", body, re.DOTALL)
        assert textarea is not None
        assert textarea.group(1).strip() == ""
        # Aucune commande importée encore → message adapté.
        assert "aucune commande importée pour l'instant" in body
        # Watermark en lecture seule + mention « ne recule jamais » (maquette 03).
        assert "ne recule jamais" in body
        # R4 — bouton retour (maquette 03).
        assert "Retour aux soutiens" in body
        # RBAC R7 — point d'entrée vers le panel de qualification.
        assert "Qualification HelloAsso" in body
        assert 'href="/members/helloasso/qualification"' in body

    def test_no_credential_fields(self, bureau_client: FlaskClient) -> None:
        """Décision 2-a : aucun champ de saisie credential dans l'UI."""
        body = bureau_client.get("/members/helloasso/parametres").data.decode()
        names = re.findall(r"<(?:input|textarea|select)[^>]*\bname=\"([^\"]+)\"", body)
        assert names, "le formulaire doit bien rendre des champs"
        assert not any("secret" in n.lower() or "client" in n.lower() for n in names)

    def test_watermark_displayed(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_sync_state(app, date(2026, 12, 1))
        body = bureau_client.get("/members/helloasso/parametres").data.decode()
        assert "01/12/2026" in body

    def test_prefill_from_settings(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_settings(
            app,
            sync_enabled=False,
            patterns=json.dumps(["Soutien", "adhésion 2027"], ensure_ascii=False),
            start_date=date(2026, 12, 1),
        )
        body = bureau_client.get("/members/helloasso/parametres").data.decode()
        assert "checked" not in _input_tag(body, "sync-enabled")
        assert "Soutien" in body
        assert "adhésion 2027" in body
        assert "2026-12-01" in body  # input type=date → valeur ISO


# ---------------------------------------------------------------------------
# R3 — Réglages : POST (motifs JSON, sync, date, updated_at)
# ---------------------------------------------------------------------------


class TestSettingsPost:
    def test_patterns_saved_as_json(self, app: Flask, bureau_client: FlaskClient) -> None:
        response = bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "Soutien\nadhésion 2027",
                "start_date": "",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Réglages HelloAsso enregistrés." in response.data.decode()
        stored = _get_settings(app)
        assert json.loads(stored.supporter_patterns) == ["Soutien", "adhésion 2027"]
        assert stored.sync_enabled is True
        assert stored.start_date is None

    def test_blank_lines_ignored_and_stripped(self, app: Flask, bureau_client: FlaskClient) -> None:
        bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "  Soutien \n\n\nadhésion 2027\n",
                "start_date": "",
            },
        )
        stored = _get_settings(app)
        assert json.loads(stored.supporter_patterns) == ["Soutien", "adhésion 2027"]

    def test_sync_unchecked(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_settings(app, sync_enabled=True)
        bureau_client.post(
            "/members/helloasso/parametres",
            data={"supporter_patterns": "Soutien", "start_date": ""},
        )
        assert _get_settings(app).sync_enabled is False

    def test_sync_checked(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_settings(app, sync_enabled=False)
        bureau_client.post(
            "/members/helloasso/parametres",
            data={"sync_enabled": "y", "supporter_patterns": "", "start_date": ""},
        )
        assert _get_settings(app).sync_enabled is True

    def test_empty_start_date_stored_as_null(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_settings(app, start_date=date(2026, 1, 1))
        response = bureau_client.post(
            "/members/helloasso/parametres",
            data={"sync_enabled": "y", "supporter_patterns": "Soutien", "start_date": ""},
            follow_redirects=True,
        )
        assert "Réglages HelloAsso enregistrés." in response.data.decode()
        assert _get_settings(app).start_date is None

    def test_valid_start_date_stored(self, app: Flask, bureau_client: FlaskClient) -> None:
        bureau_client.post(
            "/members/helloasso/parametres",
            data={"sync_enabled": "y", "supporter_patterns": "", "start_date": "2026-12-01"},
        )
        assert _get_settings(app).start_date == date(2026, 12, 1)

    def test_invalid_start_date_flashes_error_and_changes_nothing(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        _make_settings(
            app,
            sync_enabled=True,
            patterns=json.dumps(["ancien"]),
            start_date=date(2026, 3, 1),
        )
        response = bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "nouveau",
                "start_date": "pas-une-date",
            },
            follow_redirects=True,
        )
        body = response.data.decode()
        assert "alert-danger" in body  # flash danger (pattern flash existant)
        stored = _get_settings(app)
        assert json.loads(stored.supporter_patterns) == ["ancien"]  # inchangé
        assert stored.start_date == date(2026, 3, 1)  # inchangé
        assert stored.sync_enabled is True  # inchangé

    def test_updated_at_refreshed(self, app: Flask, bureau_client: FlaskClient) -> None:
        old = datetime(2020, 1, 1, tzinfo=UTC)
        _make_settings(app, updated_at=old)
        bureau_client.post(
            "/members/helloasso/parametres",
            data={"sync_enabled": "y", "supporter_patterns": "", "start_date": ""},
        )
        assert _get_settings(app).updated_at > old


# ---------------------------------------------------------------------------
# R4 — Point d'entrée depuis la liste des membres
# ---------------------------------------------------------------------------


class TestEntryPoint:
    def test_member_list_links_to_soutiens(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        body = bureau_client.get("/members/").data.decode()
        assert "Soutiens" in body
        assert 'href="/members/soutiens"' in body

    def test_member_list_links_to_qualification(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        response = bureau_client.get("/members/")
        assert response.status_code == 200
        body = response.data.decode()
        assert 'href="/members/helloasso/qualification"' in body
        assert "Qualification HelloAsso" in body
