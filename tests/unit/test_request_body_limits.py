"""Plafond du corps des requêtes : anonymes à PUBLIC_MAX_CONTENT_LENGTH.

Le plafond global (MAX_CONTENT_LENGTH, 1 Go pour les vidéos de tombola) ne
vaut que pour les comptes connectés ; une requête anonyme au-delà de
PUBLIC_MAX_CONTENT_LENGTH reçoit 413. Le portail bénévole (lien à jeton)
garde sa propre limite. Données 100 % fictives ; aucun appel réseau.
"""

from __future__ import annotations

import io
import secrets
from datetime import UTC, datetime

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.event import Event, EventVolunteer
from tests.conftest import UserInfo


@pytest.fixture
def small_public_cap(app: Flask):
    previous = app.config["PUBLIC_MAX_CONTENT_LENGTH"]
    app.config["PUBLIC_MAX_CONTENT_LENGTH"] = 64 * 1024
    yield 64 * 1024
    app.config["PUBLIC_MAX_CONTENT_LENGTH"] = previous


def _big_file(size: int) -> tuple[io.BytesIO, str]:
    return io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * size), "image.png"


def test_default_public_cap_is_far_below_global_cap(app: Flask) -> None:
    assert app.config["PUBLIC_MAX_CONTENT_LENGTH"] <= 25 * 1024 * 1024
    assert app.config["PUBLIC_MAX_CONTENT_LENGTH"] < app.config["MAX_CONTENT_LENGTH"]


def test_anonymous_oversized_post_gets_413(client: FlaskClient, small_public_cap: int) -> None:
    resp = client.post(
        "/auth/login",
        data={"email": "x@test.com", "password": "y", "file": _big_file(small_public_cap)},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 413
    assert "trop volumineux" in resp.get_data(as_text=True)


def test_anonymous_small_post_unaffected(client: FlaskClient, small_public_cap: int) -> None:
    resp = client.post("/auth/login", data={"email": "x@test.com", "password": "y"})
    assert resp.status_code == 200


def test_connected_account_not_capped_by_public_limit(
    auth_client: FlaskClient, small_public_cap: int
) -> None:
    resp = auth_client.post(
        "/members/profile/edit",
        data={
            "first_name": "Alice",
            "last_name": "Dupont",
            "email": "membre@test.com",
            "gender": "not_specified",
            "phone": "",
            "address": "",
            "file": _big_file(small_public_cap * 2),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code != 413


def test_volunteer_portal_keeps_its_own_limit(
    app: Flask, client: FlaskClient, bureau_user: UserInfo, small_public_cap: int
) -> None:
    """Le portail bénévole relève sa limite au-delà du plafond public."""
    with app.app_context():
        app.config["GOOGLE_SHARED_DRIVE_ID"] = ""
        event = Event(
            title="Plafond",
            event_date=datetime.now(UTC),
            created_by_id=bureau_user.id,
            volunteer_token=secrets.token_urlsafe(8),
        )
        _db.session.add(event)
        _db.session.flush()
        token = secrets.token_urlsafe(16)
        _db.session.add(
            EventVolunteer(
                event_id=event.id,
                name="Vol",
                email="v@test.com",
                personal_token=token,
                confirmed=True,
            )
        )
        _db.session.commit()
    resp = client.post(
        f"/events/volunteer/portal/{token}/upload",
        data={"file": _big_file(small_public_cap * 2)},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
