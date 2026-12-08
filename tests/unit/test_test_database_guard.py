"""La suite refuse de tourner sur une base qui n'est pas une base de test."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _collect_with_database(url: str) -> subprocess.CompletedProcess:
    # Port 1 : aucune base n'y répond, le contrôle doit refuser avant toute connexion.
    env = {**os.environ, "TEST_DATABASE_URL": url}
    return subprocess.run(  # noqa: S603 — commande fixe, aucune entrée extérieure
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--collect-only",
            "tests/unit/test_test_database_guard.py",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_suite_refuses_a_development_database() -> None:
    result = _collect_with_database("postgresql://u:p@127.0.0.1:1/assoportail_dev")
    assert result.returncode == 4, result.stdout + result.stderr
    assert "assoportail_dev" in result.stdout + result.stderr


def test_suite_accepts_a_test_database() -> None:
    result = _collect_with_database("postgresql://u:p@127.0.0.1:1/assoportail_test")
    assert result.returncode == 0, result.stdout + result.stderr
