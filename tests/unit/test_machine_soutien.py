"""Tests du champ « Soutien » machine — spec 2026-12-08-machine-soutien.

§1 migration (base scratch, subprocess flask db), §2 formulaire fiche
machine, §3 popup Leaflet de la carte vitrine (texte échappé HTML).
"""

import html
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path

from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.extensions import db as _db
from app.models.center import Center, CenterStatus
from app.models.machine import Machine, MachineInstallation, MachineStatus

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
# Suffixe unique par run : d'autres sessions/lot peuvent partager le même
# serveur PostgreSQL — un nom fixe ferait DROP/CREATE en concurrence.
SCRATCH_DB = f"assoportail_soutien_migtest_{uuid.uuid4().hex[:8]}"
XSS_SOUTIEN = "<script>alert('xss')</script>"


def _make_machine(app: Flask, *, model: str = "Medieval Madness") -> int:
    with app.app_context():
        m = Machine(model=model, manufacturer="Williams", status=MachineStatus.STOCK)
        _db.session.add(m)
        _db.session.commit()
        return m.id


def _set_soutien(app: Flask, machine_id: int, valeur: str | None) -> None:
    with app.app_context():
        m = _db.session.get(Machine, machine_id)
        assert m is not None
        m.soutien = valeur
        _db.session.commit()


def _make_installed_center(app: Flask, machine_id: int, *, name: str = "Centre Soutien") -> int:
    """Installe la machine dans un centre actif géolocalisé ; renvoie le centre."""
    with app.app_context():
        c = Center(
            name=name,
            city="Mulhouse",
            zip_code="68100",
            status=CenterStatus.ACTIVE,
            latitude=47.75,
            longitude=7.33,
        )
        _db.session.add(c)
        m = _db.session.get(Machine, machine_id)
        assert m is not None
        m.status = MachineStatus.INSTALLED
        _db.session.add(
            MachineInstallation(machine_id=machine_id, center_id=c.id, installed_at=date.today())
        )
        _db.session.commit()
        return c.id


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


def _soutien_column(db_url: str) -> tuple[str, str] | None:
    """(data_type, is_nullable) de machines.soutien, ou None si absente."""
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT data_type, is_nullable FROM information_schema.columns"
                    " WHERE table_name = 'machines' AND column_name = 'soutien'"
                )
            ).fetchone()
    finally:
        engine.dispose()
    return None if row is None else (str(row[0]), str(row[1]))


def _server_url(database: str) -> str:
    """URL de `database` sur le même serveur, mot de passe NON masqué.

    Piège SQLAlchemy : ``str(URL)`` masque le mot de passe (``***``) ; un
    ``create_engine`` construit sur cette chaîne échoue l'authentification.
    Il faut ``render_as_string(hide_password=False)``.
    """
    base = make_url(os.environ["TEST_DATABASE_URL"])
    return base.set(database=database).render_as_string(hide_password=False)


def _create_scratch_db() -> str:
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))
            conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    finally:
        admin.dispose()
    return _server_url(SCRATCH_DB)


def _drop_scratch_db() -> None:
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))
    finally:
        admin.dispose()


# ---------------------------------------------------------------------------
# §1 — Modèle / migration
# ---------------------------------------------------------------------------


class TestMachineSoutienMigration:
    def test_upgrade_adds_column_downgrade_removes_it(self) -> None:
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            colonne = _soutien_column(scratch)
            assert colonne is not None, "machines.soutien absente après upgrade"
            assert colonne == ("text", "YES")

            # head a avancé au-delà de 0046 (spec signature électronique) :
            # un « downgrade » d'un cran ne redescend plus sous 0046 — on
            # cible explicitement 0045 pour tester le downgrade de 0046.
            _flask_db(["downgrade", "0045"], scratch)
            assert _soutien_column(scratch) is None
        finally:
            _drop_scratch_db()


# ---------------------------------------------------------------------------
# §2 — Formulaire fiche machine
# ---------------------------------------------------------------------------

_EDIT_DATA = {
    "model": "Medieval Madness",
    "manufacturer": "Williams",
    "serial_number": "",
    "year": "",
    "status": "stock",
    "notes": "",
}


class TestMachineSoutienForm:
    def test_create_persists_soutien(self, app: Flask, bureau_client: FlaskClient) -> None:
        response = bureau_client.post(
            "/machines/new",
            data={**_EDIT_DATA, "serial_number": "SOUT-001", "soutien": "  Café des Assos  "},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            m = _db.session.execute(
                _db.select(Machine).filter_by(serial_number="SOUT-001")
            ).scalar_one()
            assert m.soutien == "Café des Assos"

    def test_edit_persists_soutien(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _make_machine(app)
        response = bureau_client.post(
            f"/machines/{mid}/edit",
            data={**_EDIT_DATA, "soutien": "Tournoi local"},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            m = _db.session.get(Machine, mid)
            assert m is not None
            assert m.soutien == "Tournoi local"

    def test_empty_soutien_stored_as_null(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Une saisie vide ne laisse jamais de chaîne vide « » parasite."""
        mid = _make_machine(app)
        bureau_client.post(
            f"/machines/{mid}/edit",
            data={**_EDIT_DATA, "soutien": ""},
            follow_redirects=False,
        )
        with app.app_context():
            m = _db.session.get(Machine, mid)
            assert m is not None
            assert m.soutien is None

    def test_whitespace_soutien_stored_as_null(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid = _make_machine(app)
        bureau_client.post(
            f"/machines/{mid}/edit",
            data={**_EDIT_DATA, "soutien": "   "},
            follow_redirects=False,
        )
        with app.app_context():
            m = _db.session.get(Machine, mid)
            assert m is not None
            assert m.soutien is None

    def test_edit_form_prefills_soutien(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _make_machine(app)
        _set_soutien(app, mid, "Soutien pré-rempli")
        page = bureau_client.get(f"/machines/{mid}/edit").data.decode()
        assert re.search(
            r'<textarea[^>]*id="soutien"[^>]*>\s*Soutien pré-rempli\s*</textarea>', page
        )
        assert ">Soutien</label>" in page

    def test_too_long_soutien_rejected(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Limite formulaire 2000 caractères (la DB reste du Text libre)."""
        mid = _make_machine(app)
        response = bureau_client.post(
            f"/machines/{mid}/edit",
            data={**_EDIT_DATA, "soutien": "x" * 2001},
            follow_redirects=False,
        )
        assert response.status_code == 200  # formulaire ré-affiché avec erreur
        with app.app_context():
            m = _db.session.get(Machine, mid)
            assert m is not None
            assert m.soutien is None

    def test_max_length_soutien_accepted(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _make_machine(app)
        valeur = "y" * 2000
        response = bureau_client.post(
            f"/machines/{mid}/edit",
            data={**_EDIT_DATA, "soutien": valeur},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            m = _db.session.get(Machine, mid)
            assert m is not None
            assert m.soutien == valeur


class TestMachineSoutienDetail:
    def test_detail_shows_soutien_label_and_value(
        self, app: Flask, auth_client: FlaskClient
    ) -> None:
        mid = _make_machine(app)
        _set_soutien(app, mid, "Aide du tournoi")
        page = auth_client.get(f"/machines/{mid}").data.decode()
        assert ">Soutien</span>" in page
        assert "Aide du tournoi" in page

    def test_detail_escapes_soutien_html(self, app: Flask, auth_client: FlaskClient) -> None:
        mid = _make_machine(app)
        _set_soutien(app, mid, XSS_SOUTIEN)
        page = auth_client.get(f"/machines/{mid}").data.decode()
        # Auto-échappement Jinja : les délimiteurs d'angle deviennent des
        # entités — le script brut n'apparaît pas dans la page.
        assert XSS_SOUTIEN not in page
        assert "&lt;script&gt;" in page


# ---------------------------------------------------------------------------
# §3 — Popup Leaflet (carte vitrine)
# ---------------------------------------------------------------------------


def _centers_payload(page_html: str) -> list[dict[str, object]]:
    """Extrait le JSON `const centers = …` qui alimente les popups."""
    line = next(line for line in page_html.splitlines() if "const centers = " in line)
    brut = line.split("const centers = ", 1)[1].rstrip()
    payload: list[dict[str, object]] = json.loads(brut.removesuffix(";"))
    return payload


class TestMachineSoutienPopup:
    def test_popup_soutien_html_escaped_in_payload(self, app: Flask, client: FlaskClient) -> None:
        mid = _make_machine(app)
        _set_soutien(app, mid, XSS_SOUTIEN)
        _make_installed_center(app, mid)

        page = client.get("/vitrine/map").data.decode()
        # La forme brute n'apparaît nulle part dans la réponse.
        assert XSS_SOUTIEN not in page
        entry = next(c for c in _centers_payload(page) if c["name"] == "Centre Soutien")
        soutien = entry["machine_soutien"]
        assert isinstance(soutien, str)
        # Spec §3 : la réponse contient le texte soutien ÉCHAPPÉ HTML — le
        # route vitrine applique html.escape. Valeur attendue calculée par
        # html.escape (propriété « sortie échappée », pas un recopiage).
        assert soutien == html.escape(XSS_SOUTIEN)
        assert "<" not in soutien
        # Spec §3 : le template insère tel quel — pas de second esc() client
        # (sinon double-échappement affiché).
        assert "esc(center.machine_soutien)" not in page
        # Label français dans la popup.
        assert "Soutien" in page

    def test_popup_data_without_soutien(self, app: Flask, client: FlaskClient) -> None:
        mid = _make_machine(app)
        _make_installed_center(app, mid)

        page = client.get("/vitrine/map").data.decode()
        entry = next(c for c in _centers_payload(page) if c["name"] == "Centre Soutien")
        assert entry["machine_soutien"] is None
