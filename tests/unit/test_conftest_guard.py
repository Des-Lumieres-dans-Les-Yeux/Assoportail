"""Spec 2026-12-08 W6 §3 — garde dure du conftest sur le nom de la base.

Le test de la garde est un contrôle de CHAÎNE pur : aucune connexion à une
base de données — la base dev ne doit surtout pas être touchée par le test
qui vérifie qu'on refuse d'y toucher.
"""

from __future__ import annotations

import pytest

from tests.conftest import _check_test_database_url

DEV_URL = "postgresql://assoportail:devpassword@127.0.0.1:55440/assoportail_dev"
TEST_URL = "postgresql://assoportail:devpassword@127.0.0.1:55440/assoportail_test"


class TestConftestDatabaseGuard:
    def test_guard_refuses_dev_database_url(self) -> None:
        """TEST_DATABASE_URL visant la base dev → refus de démarrer la suite
        (drop_all/create_all la détruireaient)."""
        with pytest.raises(pytest.UsageError):
            _check_test_database_url(DEV_URL)

    def test_guard_accepts_test_database_url(self) -> None:
        _check_test_database_url(TEST_URL)  # ne doit pas lever

    def test_guard_accepts_any_name_containing_test(self) -> None:
        _check_test_database_url("postgresql://u:p@127.0.0.1:5432/foo_test")
        _check_test_database_url("postgresql://u:p@127.0.0.1:5432/test_foo")

    def test_guard_refuses_nameless_database_url(self) -> None:
        with pytest.raises(pytest.UsageError):
            _check_test_database_url("postgresql://u:p@127.0.0.1:5432/")
