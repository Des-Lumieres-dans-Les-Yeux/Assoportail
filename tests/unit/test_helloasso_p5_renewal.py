"""Tests unitaires — HelloAsso P5 : lien de renouvellement d'adhésion (pointage).

Contrat : specs/2026-12-11-helloasso-p5-renouvellement.md —
  - R1/MD-1 : migration 0056 — ``helloasso_settings.renewal_url``
    (String(500), nullable) ; chaîne 0055 → 0056 ; downgrade : drop colonne ;
  - R2/MD-2 : formulaire — champ optionnel, garde http(s) (même motif P4) ;
    route réglages — persistance, envoi vide → effacement, schéma invalide →
    flash d'erreur et rien n'est persisté ;
  - R3/MD-3 : profil — bouton « Renouveler mon adhésion » uniquement si l'URL
    est renseignée (``target="_blank" rel="noopener"``) ; DOM inchangé sinon ;
  - R4/MD-4 : email — ligne « Renouveler directement sur HelloAsso : » ajoutée
    iff ``renewal_url`` renseigné ; sinon corps strictement identique à
    l'existant ; objet inchangé ;
  - R5/MD-5 : écran réglages — champ entre « Première date à importer » et
    l'alerte watermark (maquette 02) ;
  - tâche : ``check_membership_expiry`` transmet l'URL des réglages au mailer
    (lu une fois par run) ; sans réglage, aucune ligne ajoutée.

``_deliver`` (frontière Gmail/SMTP) est mocké — **aucun réseau sortant**.
Migration 0056 vérifiée sur base PostgreSQL jetable (pattern ``flask db`` de
test_rbac_soutien_migration). CSRF désactivé en config de test.

Données 100 % fictives ; e-mails @example.com / @test.com uniquement.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.extensions import db as _db
from app.models.helloasso import HelloAssoSettings
from app.models.member import Membership, MembershipSource
from tests.conftest import UserInfo

FORM_URL = "https://www.helloasso.com/associations/asso-test/formulaires/adhesion"
PORTAL_URL = "https://portail.test.example/members"

REPO_ROOT = Path(__file__).resolve().parents[2]
# Suffixe unique par run : d'autres sessions/lots peuvent partager le même
# serveur PostgreSQL — un nom fixe ferait DROP/CREATE en concurrence.
SCRATCH_DB = f"assoportail_p5_migtest_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Helpers — base scratch + subprocess flask db (pattern test_tombola_helloasso)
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
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql))]
    finally:
        engine.dispose()


def _column_shape(db_url: str) -> tuple[str, str, int | None] | None:
    """(is_nullable, data_type, character_maximum_length) de ``renewal_url``."""
    rows = _query(
        db_url,
        "SELECT is_nullable, data_type, character_maximum_length"
        " FROM information_schema.columns"
        " WHERE table_name = 'helloasso_settings' AND column_name = 'renewal_url'",  # noqa: S608
    )
    return (rows[0][0], rows[0][1], rows[0][2]) if rows else None


# ---------------------------------------------------------------------------
# Helpers — réglages, adhésions, corps d'email de référence
# ---------------------------------------------------------------------------


def _make_settings(app: Flask, renewal_url: str | None = None) -> None:
    """Insère la ligne singleton de réglages avec ``renewal_url`` donné."""
    with app.app_context():
        settings = HelloAssoSettings.get()
        settings.renewal_url = renewal_url
        _db.session.commit()


def _get_renewal_url(app: Flask) -> str | None:
    with app.app_context():
        settings = HelloAssoSettings.get()
        return settings.renewal_url


def _add_membership(app: Flask, user_id: int, *, expires_in: int) -> None:
    """Insère une adhésion expirant dans ``expires_in`` jours (pattern P2)."""
    expires = date.today() + timedelta(days=expires_in)
    with app.app_context():
        _db.session.add(
            Membership(
                user_id=user_id,
                source=MembershipSource.CASH,
                amount=Decimal("20.00"),
                started_at=expires - timedelta(days=365),
                expires_at=expires,
                is_pending=False,
            )
        )
        _db.session.commit()


def _expected_body(full_name: str, expires_at: date, days: int, *, renewal_url: str | None) -> str:
    """Corps exact de l'email de rappel — avec ou sans ligne HelloAsso (MD-4)."""
    helloasso_line = (
        f"Renouveler directement sur HelloAsso :\n{renewal_url}\n\n" if renewal_url else ""
    )
    return (
        f"Bonjour {full_name},\n\n"
        f"Votre adhésion à l'association arrive à expiration "
        f"le {expires_at.strftime('%d/%m/%Y')} "
        f"(dans {days} jour{'s' if days > 1 else ''}).\n\n"
        f"Pour renouveler votre adhésion, rendez-vous sur le portail :\n{PORTAL_URL}\n\n"
        f"{helloasso_line}"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )


# ---------------------------------------------------------------------------
# R1/MD-1 — migration 0056 : chaîne + roundtrip colonne sur base jetable
# ---------------------------------------------------------------------------


class TestMigration0056:
    def test_revision_chain_0055_to_0056(self) -> None:
        """Chaîne intacte : 0055 déréférence 0054 ; 0056 déréférence 0055."""
        m55 = _load_migration_module("0055_treasury_helloasso_order_id.py")
        m56 = _load_migration_module("0056_helloasso_settings_renewal_url.py")
        assert (m55.revision, m55.down_revision) == ("0055", "0054")
        assert (m56.revision, m56.down_revision) == ("0056", "0055")

    def test_column_roundtrip_on_scratch_db(self) -> None:
        """Upgrade head → colonne nullable varchar(500) ; downgrade 0055 →
        colonne supprimée ; replay upgrade head."""
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) == ("YES", "character varying", 500)
            _flask_db(["downgrade", "0055"], scratch)
            assert _column_shape(scratch) is None
            _flask_db(["upgrade", "head"], scratch)
            assert _column_shape(scratch) is not None
        finally:
            _drop_scratch_db()


# ---------------------------------------------------------------------------
# R2/MD-2 — formulaire : optionnel, garde http(s) (même motif que P4)
# ---------------------------------------------------------------------------


class TestRenewalUrlForm:
    def _validate(self, app: Flask, value: str | None) -> tuple[bool, list[str]]:
        from werkzeug.datastructures import MultiDict

        from app.blueprints.members.forms import HelloAssoSettingsForm

        with app.test_request_context("/"):
            # formdata (et non data=) : c'est le chemin réel d'un POST —
            # Optional() inspecte field.raw_data, jamais renseigné via data=.
            formdata = MultiDict({} if value is None else {"renewal_url": value})
            form = HelloAssoSettingsForm(formdata=formdata)
            valid = form.validate()
            return valid, list(form.renewal_url.errors)

    def test_https_url_accepted(self, app: Flask) -> None:
        assert self._validate(app, FORM_URL)[0] is True

    def test_http_url_accepted(self, app: Flask) -> None:
        assert self._validate(app, "http://exemple.test/adhesion")[0] is True

    def test_empty_accepted(self, app: Flask) -> None:
        assert self._validate(app, "")[0] is True
        assert self._validate(app, None)[0] is True

    def test_javascript_scheme_rejected(self, app: Flask) -> None:
        valid, errors = self._validate(app, "javascript:alert(1)")
        assert valid is False
        assert errors  # message d'erreur de formulaire (pas d'exception nue)

    def test_ftp_scheme_rejected(self, app: Flask) -> None:
        valid, errors = self._validate(app, "ftp://exemple.test/adhesion")
        assert valid is False
        assert errors


# ---------------------------------------------------------------------------
# R2/R5 — route réglages : champ affiché, persistance, vide → efface, garde
# ---------------------------------------------------------------------------


class TestSettingsRoute:
    def test_get_renders_renewal_field_between_start_date_and_watermark(
        self, bureau_client: FlaskClient
    ) -> None:
        """MD-5 / maquette 02 : libellé, type=url, placeholder, aide, position."""
        body = bureau_client.get("/members/helloasso/parametres").data.decode()
        assert "Lien de renouvellement (campagne HelloAsso)" in body
        assert 'name="renewal_url"' in body
        assert 'type="url"' in body
        assert "https://www.helloasso.com/..." in body  # placeholder
        assert "Renouveler mon adhésion" in body  # texte d'aide
        assert "J-30 / J-7" in body
        assert "Laissez vide pour masquer" in body
        # Position : entre « Première date à importer » et l'alerte watermark.
        assert body.index("Première date à importer") < body.index('name="renewal_url"')
        assert body.index('name="renewal_url"') < body.index("Watermark anti-double-import")

    def test_save_persists_url(self, app: Flask, bureau_client: FlaskClient) -> None:
        bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "",
                "start_date": "",
                "renewal_url": FORM_URL,
            },
            follow_redirects=True,
        )
        assert _get_renewal_url(app) == FORM_URL

    def test_empty_save_clears_url(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_settings(app, renewal_url=FORM_URL)
        bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "",
                "start_date": "",
                "renewal_url": "",
            },
            follow_redirects=True,
        )
        assert _get_renewal_url(app) is None

    def test_invalid_scheme_flashes_error_and_persists_nothing(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Garde anti-XSS : schéma refusé → flash danger, valeur inchangée."""
        _make_settings(app, renewal_url=FORM_URL)
        response = bureau_client.post(
            "/members/helloasso/parametres",
            data={
                "sync_enabled": "y",
                "supporter_patterns": "",
                "start_date": "",
                "renewal_url": "javascript:alert(1)",
            },
            follow_redirects=True,
        )
        body = response.data.decode()
        assert "alert-danger" in body
        assert "http(s)" in body
        assert _get_renewal_url(app) == FORM_URL  # rien n'est persisté


# ---------------------------------------------------------------------------
# R3/MD-3 — profil : bouton conditionnel (maquette 01, états A/B)
# ---------------------------------------------------------------------------


class TestProfileRenewalButton:
    def test_button_shown_with_href_target_rel(
        self, app: Flask, auth_client: FlaskClient, member_user: UserInfo
    ) -> None:
        """État A : bouton + href stocké + nouvel onglet ; affiché même sans
        cotisation au portail (cas « adhérer », MD-3)."""
        _make_settings(app, renewal_url=FORM_URL)
        body = auth_client.get("/members/profile").data.decode()
        assert "Renouveler mon adhésion" in body
        assert f'href="{FORM_URL}"' in body
        assert 'target="_blank"' in body
        assert 'rel="noopener"' in body
        assert "btn-outline-primary btn-sm" in body
        assert "bi-arrow-repeat" in body
        # Le membre du fixture n'a aucune cotisation : le bouton reste affiché.
        assert "Aucune cotisation enregistrée." in body

    def test_button_absent_when_url_unset(
        self, app: Flask, auth_client: FlaskClient, member_user: UserInfo
    ) -> None:
        """État B : DOM inchangé — aucun bouton, aucune URL HelloAsso."""
        body = auth_client.get("/members/profile").data.decode()
        assert "Renouveler mon adhésion" not in body
        assert "helloasso.com" not in body
        assert "Mes cotisations" in body


# ---------------------------------------------------------------------------
# R4/MD-4 — mailer : ligne HelloAsso iff URL renseignée, objet inchangé
# ---------------------------------------------------------------------------


class TestExpiryEmail:
    def _send(self, renewal_url: str | None):
        from app.services.mailer import send_membership_expiry_email

        with patch("app.services.mailer._deliver") as deliver:
            send_membership_expiry_email(
                to_email="marie@example.com",
                full_name="Marie Test",
                expires_at=date(2026, 9, 1),
                days_remaining=30,
                portal_url=PORTAL_URL,
                renewal_url=renewal_url,
            )
        return deliver.call_args

    def test_helloasso_line_added_when_url_set(self) -> None:
        call = self._send(FORM_URL)
        assert call.args[1] == "Votre adhésion expire dans 30 jours"  # objet inchangé
        assert call.args[2] == _expected_body(
            "Marie Test", date(2026, 9, 1), 30, renewal_url=FORM_URL
        )

    def test_body_strictly_unchanged_without_url(self) -> None:
        call = self._send(None)
        assert call.args[1] == "Votre adhésion expire dans 30 jours"
        body = call.args[2]
        assert body == _expected_body("Marie Test", date(2026, 9, 1), 30, renewal_url=None)
        assert "HelloAsso" not in body


# ---------------------------------------------------------------------------
# Tâche quotidienne : l'URL des réglages est transmise au mailer (MD-4)
# ---------------------------------------------------------------------------


class TestExpiryTaskPassesRenewalUrl:
    def test_settings_url_reaches_email_body(self, app: Flask, member_user: UserInfo) -> None:
        from app.tasks.reminders import check_membership_expiry

        _add_membership(app, member_user.id, expires_in=30)
        _make_settings(app, renewal_url=FORM_URL)

        with (
            app.test_request_context(),
            patch("app.services.mailer._deliver") as deliver,
        ):
            # .run() bypasse le wrapper ContextTask (pattern test_membership_expiry).
            check_membership_expiry.run()

        assert deliver.call_count == 1
        body = deliver.call_args.args[2]
        assert f"Renouveler directement sur HelloAsso :\n{FORM_URL}\n\n" in body

    def test_no_renewal_url_no_helloasso_line(self, app: Flask, member_user: UserInfo) -> None:
        from app.tasks.reminders import check_membership_expiry

        _add_membership(app, member_user.id, expires_in=30)
        # Aucun réglage créé : get() auto-crée la ligne avec renewal_url NULL.

        with (
            app.test_request_context(),
            patch("app.services.mailer._deliver") as deliver,
        ):
            check_membership_expiry.run()

        assert deliver.call_count == 1
        assert "HelloAsso" not in deliver.call_args.args[2]
