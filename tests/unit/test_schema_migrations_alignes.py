"""Le schéma des migrations et celui des modèles sont identiques.

Le conftest construit la base de test depuis les modèles (``create_all``),
la production depuis les migrations (``flask db upgrade``) : tout écart
signifie que les tests ne vérifient pas le schéma réellement déployé, et
que la prochaine migration autogénérée embarquerait cet écart sans qu'on
l'ait décidé (ex. ON DELETE CASCADE à la place de SET NULL sur les
créateurs de tâches et de réunions).

Contrôle : base PostgreSQL jetable, ``flask db upgrade`` puis
``flask db check`` (aucune opération en attente). Même pattern que
``test_rbac_soutien_migration.py``. Base vide : aucune donnée réelle.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRATCH_DB = f"assoportail_schema_check_{uuid.uuid4().hex[:8]}"


def _server_url(database: str) -> str:
    base = make_url(os.environ["TEST_DATABASE_URL"])
    return base.set(database=database).render_as_string(hide_password=False)


def _admin_execute(sql: str) -> None:
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(sql))
    finally:
        admin.dispose()


def _flask_db(args: list[str], db_url: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "FLASK_APP": "wsgi.py",
        "APP_CONFIG": "test",
        "TEST_DATABASE_URL": db_url,
    }
    return subprocess.run(  # noqa: S603 — argv fixe, sys.executable du venv de test
        [sys.executable, "-m", "flask", "db", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )


@pytest.fixture
def migrated_db_url():
    _admin_execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"')
    _admin_execute(f'CREATE DATABASE "{SCRATCH_DB}"')
    url = _server_url(SCRATCH_DB)
    try:
        proc = _flask_db(["upgrade"], url)
        assert proc.returncode == 0, proc.stderr[-2000:]
        yield url
    finally:
        _admin_execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"')


def test_models_match_migrated_schema(migrated_db_url: str) -> None:
    proc = _flask_db(["check"], migrated_db_url)
    assert proc.returncode == 0, (
        "Écart entre les modèles et les migrations — aligner les modèles sur la "
        "base (ou écrire la migration voulue) :\n" + proc.stderr[-4000:]
    )
