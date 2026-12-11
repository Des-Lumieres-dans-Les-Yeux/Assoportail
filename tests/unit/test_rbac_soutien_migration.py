"""Tests de migration — lot RBAC « Membre soutien » (spec §3 point 1).

Contrat : specs/2026-12-10-rbac-soutiens.md R5/R7 —
  - migration 0052 : ``ALTER TYPE user_role ADD VALUE IF NOT EXISTS
    'soutien'`` (autocommit_block) + ``DROP TABLE helloasso_supporters`` ;
    downgrade symétrique : table recréée vide + valeur d'enum retirée ;
  - migration 0053 : table ``helloasso_pending_items`` (``helloasso_item_id``
    unique, colonnes R7) ; downgrade : table supprimée ;
  - idempotence : cycle upgrade → downgrade → upgrade rejouable.

Même pattern que ``test_machine_soutien.py`` : base PostgreSQL jetable
(nom unique par run — d'autres sessions peuvent partager le serveur) +
``flask db`` en subprocess. **Aucune donnée réelle** : la base scratch est
vide, seule la forme du schéma est vérifiée.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
# Suffixe unique par run : d'autres sessions/lots peuvent partager le même
# serveur PostgreSQL — un nom fixe ferait DROP/CREATE en concurrence.
SCRATCH_DB = f"assoportail_rbac_migtest_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Helpers — base scratch + subprocess flask db (pattern test_machine_soutien)
# ---------------------------------------------------------------------------


def _server_url(database: str) -> str:
    """URL de `database` sur le même serveur, mot de passe NON masqué.

    Piège SQLAlchemy : ``str(URL)`` masque le mot de passe (``***``) ; un
    ``create_engine`` construit sur cette chaîne échoue l'authentification.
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


def _user_role_values(db_url: str) -> list[str]:
    """Valeurs du type enum PG ``user_role`` (ordre de déclaration)."""
    rows = _query(
        db_url,
        "SELECT e.enumlabel FROM pg_enum e"
        " JOIN pg_type t ON t.oid = e.enumtypid"
        " WHERE t.typname = 'user_role' ORDER BY e.enumsortorder",
    )
    return [r[0] for r in rows]


def _table_exists(db_url: str, table: str) -> bool:
    # noqa: S608 — identifiants internes figés (littéraux aux appels), test only
    rows = _query(
        db_url,
        f"SELECT COUNT(*) FROM information_schema.tables WHERE table_name = '{table}'",  # noqa: S608
    )
    return rows[0][0] > 0


def _has_unique_on(db_url: str, table: str, column: str) -> bool:
    """Vrai si un index UNIQUE couvre `column` sur `table`."""
    rows = _query(
        db_url,
        # noqa: S608 — identifiants internes figés (littéraux aux appels), test only
        "SELECT COUNT(*) FROM pg_index i"  # noqa: S608
        " JOIN pg_attribute a ON a.attrelid = i.indrelid"
        "   AND a.attnum = ANY(i.indkey)"
        f" WHERE i.indrelid = '{table}'::regclass AND i.indisunique"
        f" AND a.attname = '{column}'",
    )
    return rows[0][0] > 0


# ---------------------------------------------------------------------------
# 0052 — enum + suppression de helloasso_supporters
# ---------------------------------------------------------------------------


class TestMigration0052:
    def test_upgrade_adds_soutien_value_and_drops_supporters_table(
        self,
    ) -> None:
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            values = _user_role_values(scratch)
            assert "soutien" in values
            # Les valeurs existantes sont conservées (member/bureau d'abord).
            assert values[:2] == ["member", "bureau"]
            assert not _table_exists(scratch, "helloasso_supporters")
        finally:
            _drop_scratch_db()

    def test_downgrade_restores_table_and_removes_enum_value(self) -> None:
        """Downgrade symétrique : table recréée vide + valeur 'soutien' retirée."""
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            _flask_db(["downgrade", "0051"], scratch)
            assert _table_exists(scratch, "helloasso_supporters")
            assert "soutien" not in _user_role_values(scratch)
            # Table recréée VIDE (aucune ligne — la prod avait 0 ligne).
            rows = _query(scratch, "SELECT COUNT(*) FROM helloasso_supporters")
            assert rows[0][0] == 0
        finally:
            _drop_scratch_db()

    def test_upgrade_downgrade_upgrade_cycle_is_replayable(self) -> None:
        """Idempotence au niveau alembic : le cycle complet se rejoue."""
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            _flask_db(["downgrade", "0051"], scratch)
            _flask_db(["upgrade", "head"], scratch)
            assert "soutien" in _user_role_values(scratch)
            assert not _table_exists(scratch, "helloasso_supporters")
            assert _table_exists(scratch, "helloasso_pending_items")
        finally:
            _drop_scratch_db()


# ---------------------------------------------------------------------------
# 0053 — helloasso_pending_items
# ---------------------------------------------------------------------------


class TestMigration0053:
    def test_pending_table_shape_after_upgrade(self) -> None:
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            assert _table_exists(scratch, "helloasso_pending_items")
            # Clé unique d'import (R7 : dédup par helloasso_item_id).
            assert _has_unique_on(scratch, "helloasso_pending_items", "helloasso_item_id")
            columns = {
                r[0]
                for r in _query(
                    scratch,
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_name = 'helloasso_pending_items'",
                )
            }
            assert {
                "id",
                "helloasso_item_id",
                "helloasso_order_id",
                "first_name",
                "last_name",
                "amount",
                "order_date",
                "item_name",
                "reason",
                "status",
                "created_at",
            } <= columns
        finally:
            _drop_scratch_db()

    def test_downgrade_drops_pending_table(self) -> None:
        scratch = _create_scratch_db()
        try:
            _flask_db(["upgrade", "head"], scratch)
            _flask_db(["downgrade", "0052"], scratch)
            assert not _table_exists(scratch, "helloasso_pending_items")
            # 0052 conservé : la table supporters n'est pas recréee ici.
            assert not _table_exists(scratch, "helloasso_supporters")
        finally:
            _drop_scratch_db()
