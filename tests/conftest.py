"""Pytest fixtures shared across the test suite.

Database strategy
-----------------
All tests use PostgreSQL — no SQLite.

Design choices:
  - ``app`` is session-scoped; tables are created once, dropped at end.
  - **No persistent app context** is kept alive between tests.  Each fixture
    that needs the DB opens its own ``app.app_context()`` and closes it.
    This prevents Flask-Login's ``g._login_user`` cache from leaking across
    tests when using a single long-lived context.
  - User fixtures return ``UserInfo`` dataclasses, not SQLAlchemy instances.
    This avoids DetachedInstanceError entirely — there is no session to detach
    from.  The dataclass mirrors the User model's public interface so tests
    calling ``member_user.check_password()`` or ``member_user.is_bureau``
    continue to work without change.
  - ``clean_db`` truncates all tables after every test for clean isolation.
"""

import dataclasses
import os
import sys
from collections.abc import Callable, Iterator

import bcrypt
import pytest
from dotenv import load_dotenv
from sqlalchemy.engine import make_url

load_dotenv()

# ---------------------------------------------------------------------------
# Verrou d'environnement. La suite refuse de frapper PostgreSQL 5432 / Redis
# 6379 par défaut : sans export explicite, les tests tomberaient sur une autre
# pile (données réelles ou infra d'un autre projet). Les variables viennent de
# l'environnement ou du .env chargé ci-dessus. Contournement explicite :
# ALLOW_DEFAULT_TEST_INFRA=1, avec un avertissement.
# ---------------------------------------------------------------------------
_missing_env = [name for name in ("TEST_DATABASE_URL", "REDIS_URL") if not os.environ.get(name)]
if _missing_env:
    if os.environ.get("ALLOW_DEFAULT_TEST_INFRA") == "1":
        print(
            "\033[1;31m"
            "⚠ ALLOW_DEFAULT_TEST_INFRA=1 — suite de tests sur les infra PAR DÉFAUT "
            f"(PostgreSQL 5432, Redis 6379) : {', '.join(_missing_env)} manquante(s). "
            "Risque de données réelles touchées par erreur — assumé en conscience."
            "\033[0m",
            file=sys.stderr,
        )
    else:
        raise pytest.UsageError(
            f"Refus de frapper 5432/6379 par défaut — variable(s) manquante(s) : "
            f"{', '.join(_missing_env)}. Exportez la cible de la suite, par exemple "
            "l'infra locale du wiki : TEST_DATABASE_URL="
            "postgresql://assoportail:devpassword@127.0.0.1:55440/assoportail_test "
            "REDIS_URL=redis://127.0.0.1:56380/0. Contournement explicite "
            "(infra par défaut assumée) : ALLOW_DEFAULT_TEST_INFRA=1."
        )

# La suite vide chaque table après chaque test et supprime le schéma en fin de
# session : seule une base dont le nom finit par « _test » est acceptée.
_test_db_name = make_url(
    os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql://assoportail:devpassword@localhost:5432/assoportail_test",
    )
).database
if not (_test_db_name or "").endswith("_test"):
    raise pytest.UsageError(
        f"TEST_DATABASE_URL vise la base « {_test_db_name} » : la suite vide et supprime "
        "toutes ses tables. Utilisez une base dont le nom finit par « _test » "
        "(par exemple assoportail_test)."
    )

from flask import Flask
from flask.testing import FlaskClient

from app import create_app
from app.extensions import db as _db
from app.models.user import User, UserRole

# ---------------------------------------------------------------------------
# Lightweight user DTO — avoids SQLAlchemy session coupling in fixtures
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class UserInfo:
    """Serialisable snapshot of a User row, safe to use outside any session."""

    id: int
    email: str
    first_name: str
    last_name: str
    role: UserRole
    is_active: bool
    must_change_password: bool
    password_hash: str

    def check_password(self, password: str) -> bool:
        """Verify a plaintext password against the stored bcrypt hash."""
        return bcrypt.checkpw(password.encode("utf-8"), self.password_hash.encode("utf-8"))

    @property
    def full_name(self) -> str:
        """User's full display name."""
        return f"{self.first_name} {self.last_name}"

    @property
    def is_bureau(self) -> bool:
        """True if the user holds bureau-level access."""
        return self.role == UserRole.BUREAU


# ---------------------------------------------------------------------------
# Application and table lifecycle
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def app() -> Iterator[Flask]:
    """Create the test application and the DB schema (once per session)."""
    flask_app = create_app("test")
    with flask_app.app_context():
        _db.create_all()
    yield flask_app
    with flask_app.app_context():
        _db.drop_all()


@pytest.fixture(scope="function", autouse=True)
def clean_db(app: Flask) -> Iterator[None]:
    """Truncate all tables after every test using a short-lived context."""
    yield
    with app.app_context():
        try:
            # sorted_tables raises CircularDependencyError when mutually-referencing
            # FKs exist (e.g. tombolas ↔ tombola_tickets). Fall back to unsorted order.
            try:
                tables = list(reversed(_db.metadata.sorted_tables))
            except Exception:
                tables = list(_db.metadata.tables.values())
            for table in tables:
                _db.session.execute(table.delete())
            _db.session.commit()
        except Exception:
            _db.session.rollback()
        finally:
            _db.session.remove()


# ---------------------------------------------------------------------------
# Test client
# ---------------------------------------------------------------------------


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """Provide a fresh Flask test client (new cookie jar per test)."""
    return app.test_client()


# ---------------------------------------------------------------------------
# User fixtures — insert in DB, return a plain UserInfo dataclass
# ---------------------------------------------------------------------------


def _create_user(
    app: Flask,
    email: str,
    first_name: str,
    last_name: str,
    role: UserRole,
    is_active: bool = True,
) -> UserInfo:
    """Insert a user in the DB and return a session-free UserInfo snapshot."""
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
        _db.session.add(user)
        _db.session.commit()
        info = UserInfo(
            id=user.id,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            role=user.role,
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            password_hash=user.password_hash,
        )
        _db.session.remove()
    return info


@pytest.fixture
def member_user(app: Flask) -> UserInfo:
    """A standard active member user."""
    return _create_user(app, "membre@test.com", "Alice", "Dupont", UserRole.MEMBER)


@pytest.fixture
def bureau_user(app: Flask) -> UserInfo:
    """A bureau-level user with elevated permissions."""
    return _create_user(app, "bureau@test.com", "Bob", "Martin", UserRole.BUREAU)


@pytest.fixture
def inactive_user(app: Flask) -> UserInfo:
    """An inactive (suspended) member user."""
    return _create_user(
        app, "inactif@test.com", "Carol", "Leblanc", UserRole.MEMBER, is_active=False
    )


# ---------------------------------------------------------------------------
# Authenticated client helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def auth_client(app: Flask, member_user: UserInfo) -> FlaskClient:
    """A test client pre-logged-in as an active member (independent cookie jar)."""
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(member_user.id)
        sess["_fresh"] = True
    return c


@pytest.fixture
def bureau_client(app: Flask, bureau_user: UserInfo) -> FlaskClient:
    """A test client pre-logged-in as a bureau member (independent cookie jar)."""
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(bureau_user.id)
        sess["_fresh"] = True
    return c


# ---------------------------------------------------------------------------
# Celery tasks run as the worker would
# ---------------------------------------------------------------------------


def run_as_worker(
    app: Flask, monkeypatch: pytest.MonkeyPatch, task, record: Callable[[str, str, str], None]
) -> None:
    """Make ``task.delay`` run the task at once, the way the worker runs it.

    The task gets its own app context, hence its own database session and
    transaction, like a worker process, and the request context the worker
    pushes on TASK_BASE_URL. Each email it delivers is handed to *record* as
    (to, subject, body) instead of SMTP.
    """
    import app.services.mailer as mailer

    def delay(*args):
        with monkeypatch.context() as m:
            m.setattr(mailer, "_deliver", record)
            with app.app_context():
                with app.test_request_context(base_url=app.config["TASK_BASE_URL"] or None):
                    return task.run(*args)

    monkeypatch.setattr(task, "delay", delay)
