"""Spec 2026-11-22-import-perf-fixes — §1 dashboard, §2 import N+1, §3 bcrypt, §4 gthread."""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.member import Membership, MembershipSource
from app.models.user import User
from tests.conftest import UserInfo

REPO_ROOT = Path(__file__).resolve().parents[2]


def _csv_bytes(rows: list[tuple[str, str, str, str]]) -> bytes:
    """Build a minimal members CSV: first_name, last_name, email, role rows."""
    lines = ["first_name,last_name,email,phone,address,gender,role"]
    lines += [f"{fn},{ln},{em},,,,,{role}" for fn, ln, em, role in rows]
    return "\n".join(lines).encode("utf-8")


def _count_users(app: Flask) -> int:
    with app.app_context():
        return _db.session.scalar(_db.select(_db.func.count()).select_from(User))


# ---------------------------------------------------------------------------
# §1 — Dashboard 500: url_for param name
# ---------------------------------------------------------------------------


def test_dashboard_renders_member_detail_link(
    app: Flask, bureau_client: FlaskClient, member_user: UserInfo
) -> None:
    """Bureau dashboard with an expiring member returns 200 and links /members/<id>."""
    with app.app_context():
        today = date.today()
        _db.session.add(
            Membership(
                user_id=member_user.id,
                source=MembershipSource.CASH,
                amount=Decimal("30.00"),
                started_at=today - timedelta(days=355),
                expires_at=today + timedelta(days=10),
                is_pending=False,
            )
        )
        _db.session.commit()

    response = bureau_client.get("/")
    assert response.status_code == 200
    assert f"/members/{member_user.id}" in response.data.decode()


# ---------------------------------------------------------------------------
# §2 / §3 — Member import: batch existence check, per-member activation link
# ---------------------------------------------------------------------------


def _patch_email_task(monkeypatch) -> list[tuple[str, str, str]]:
    """Capture les e-mails pré-rédigés remis à la file (spec 2026-12-05 MD-1)."""
    import app.tasks.notifications as notifications

    calls: list[tuple[str, str, str]] = []

    def fake_delay(to_email: str, subject: str, body: str):
        calls.append((to_email, subject, body))
        return None

    monkeypatch.setattr(notifications.send_email_task, "delay", fake_delay)
    return calls


def test_import_creates_new_ignores_existing(
    app: Flask, bureau_client: FlaskClient, member_user: UserInfo, monkeypatch
) -> None:
    """2 new + 1 existing row → 2 users created, 1 ignored flash, 2 queued emails."""
    calls = _patch_email_task(monkeypatch)
    csv_bytes = _csv_bytes(
        [
            ("Jean", "Lefevre", "jean@test.com", "member"),
            ("Marie", "Moreau", "marie@test.com", "member"),
            ("Alice", "Dupont", member_user.email, "member"),
        ]
    )

    base = _count_users(app)
    response = bureau_client.post(
        "/members/import",
        data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert _count_users(app) == base + 2
    assert len(calls) == 2
    body = response.data.decode()
    assert f"« {member_user.email} » ignoré (existe déjà)" in body


def test_reimport_same_csv_creates_none(
    app: Flask, bureau_client: FlaskClient, member_user: UserInfo, monkeypatch
) -> None:
    """Second import of the same CSV → 0 new users, N+M ignored, no queued emails."""
    calls = _patch_email_task(monkeypatch)
    csv_bytes = _csv_bytes(
        [
            ("Jean", "Lefevre", "jean@test.com", "member"),
            ("Marie", "Moreau", "marie@test.com", "member"),
            ("Alice", "Dupont", member_user.email, "member"),
        ]
    )

    base = _count_users(app)
    first = bureau_client.post(
        "/members/import",
        data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
        follow_redirects=True,
    )
    assert first.status_code == 200
    assert first.data.decode().count("ignoré (existe déjà)") == 1
    assert _count_users(app) == base + 2
    assert len(calls) == 2

    second = bureau_client.post(
        "/members/import",
        data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
        follow_redirects=True,
    )
    assert second.status_code == 200
    assert second.data.decode().count("ignoré (existe déjà)") == 3
    assert _count_users(app) == base + 2  # 0 created on re-import
    assert len(calls) == 2  # no new task queued on re-import


def test_import_activation_tokens_match_members(
    app: Flask, bureau_client: FlaskClient, monkeypatch
) -> None:
    """Each imported member gets THEIR OWN activation link (spec 2026-12-05 MD-1).

    Rewritten from the old password-in-queue test: the task queue only holds
    pre-composed messages; the token inside the email addressed to a member
    matches the hash stored for THAT member, and no usable password exists.
    """
    import hashlib
    import re

    calls = _patch_email_task(monkeypatch)
    csv_bytes = _csv_bytes(
        [
            ("Jean", "Lefevre", "jean@test.com", "member"),
            ("Marie", "Moreau", "marie@test.com", "bureau"),
        ]
    )
    response = bureau_client.post(
        "/members/import", data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")}
    )
    assert response.status_code == 302
    assert len(calls) == 2

    url_re = re.compile(r"/auth/activate/([A-Za-z0-9_\-]+)")
    token_by_email: dict[str, str] = {}
    for to_email, _subject, body in calls:
        match = url_re.search(body)
        assert match is not None, f"pas de lien d'activation dans l'email de {to_email}"
        token_by_email[to_email] = match.group(1)
    assert set(token_by_email) == {"jean@test.com", "marie@test.com"}

    with app.app_context():
        by_email = {
            u.email: u
            for u in _db.session.scalars(
                _db.select(User).where(User.email.in_(["jean@test.com", "marie@test.com"]))
            ).all()
        }
        assert set(by_email) == {"jean@test.com", "marie@test.com"}
        jean, marie = by_email["jean@test.com"], by_email["marie@test.com"]
        jean_hash = hashlib.sha256(token_by_email["jean@test.com"].encode()).hexdigest()
        marie_hash = hashlib.sha256(token_by_email["marie@test.com"].encode()).hexdigest()
        assert jean.activation_token_hash == jean_hash
        assert marie.activation_token_hash == marie_hash
        assert jean.activation_token_hash != marie_hash
        # Aucun mot de passe temporaire en file : le hash stocké est aléatoire.
        assert not jean.check_password("motdepasse123")
        assert not marie.check_password("motdepasse123")
        assert jean.must_change_password
        assert marie.must_change_password


# ---------------------------------------------------------------------------
# §4 — Gunicorn gthread flag in entrypoint
# ---------------------------------------------------------------------------


def test_entrypoint_gunicorn_threads_flag() -> None:
    """entrypoint.sh launches gunicorn with --threads "${GUNICORN_THREADS:-4}"."""
    content = (REPO_ROOT / "docker" / "entrypoint.sh").read_text()
    assert '--threads "${GUNICORN_THREADS:-4}"' in content


def test_import_duplicate_email_within_csv(
    app: Flask, bureau_client: FlaskClient, member_user: UserInfo, monkeypatch
) -> None:
    """The same new email twice in one CSV → 1 user created, both rows ignored, no 500.

    Regression: the pre-DB single email pre-load no longer sees rows created
    earlier in the same import — duplicates must be tracked within the batch.
    """
    calls = _patch_email_task(monkeypatch)
    csv_bytes = _csv_bytes(
        [
            ("Jean", "Lefevre", "jean@test.com", "member"),
            ("Jean", "Lefevre", "jean@test.com", "member"),
            ("Alice", "Dupont", member_user.email, "member"),
        ]
    )

    base = _count_users(app)
    response = bureau_client.post(
        "/members/import",
        data={"csv_file": (io.BytesIO(csv_bytes), "membres.csv")},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert _count_users(app) == base + 1
    assert response.data.decode().count("ignoré (existe déjà)") == 2
    assert len(calls) == 1


def test_shared_tasks_resolve_real_app_in_worker_threads() -> None:
    """spec §4 — gthread : les requêtes tournent hors du thread principal.
    Un @shared_task doit résoudre l'app réelle (broker Redis), pas le
    placeholder Celery par défaut (amqp://localhost:5672) : sinon l'email
    pré-rédigé part sur le broker AMQP et l'import échoue (500)."""
    import threading

    from app.tasks import celery as app_celery
    from app.tasks.notifications import send_email_task

    box: dict = {}

    def probe() -> None:
        bound = send_email_task._get_current_object()
        box["main"] = bound.app.main
        box["broker"] = bound.app.conf.broker_url

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    assert box["main"] == app_celery.main
    assert str(box["broker"]).startswith("redis://")
