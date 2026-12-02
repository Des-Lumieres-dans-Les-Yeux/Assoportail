"""Tests pour le service Web Push — chargement de la clé privée VAPID."""

import logging
from typing import Any

import pytest
from flask import Flask
from py_vapid import Vapid

from app.extensions import db as _db
from app.models.push_subscription import PushSubscription
from app.services.push import send_push_notification
from tests.conftest import UserInfo


def _pem() -> str:
    vapid = Vapid()
    vapid.generate_keys()
    return vapid.private_pem().decode()


@pytest.fixture
def webpush_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace pywebpush.webpush with a recorder (no network)."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("pywebpush.webpush", lambda **kwargs: calls.append(kwargs))
    return calls


@pytest.fixture
def subscribed_user(app: Flask, member_user: UserInfo) -> UserInfo:
    with app.app_context():
        _db.session.add(
            PushSubscription(
                user_id=member_user.id, endpoint="https://push.example/1", p256dh="p", auth="a"
            )
        )
        _db.session.commit()
    return member_user


def _send(app: Flask, user: UserInfo, key: str) -> None:
    app.config["VAPID_PRIVATE_KEY_PEM"] = key
    app.config["VAPID_CLAIMS_EMAIL"] = "admin@example.org"
    with app.app_context():
        send_push_notification([user.id], "Titre", "Corps")


class TestVapidKeyLoading:
    def test_multiline_pem_is_loaded_as_vapid_object(
        self, app: Flask, subscribed_user: UserInfo, webpush_calls: list[dict[str, Any]]
    ) -> None:
        _send(app, subscribed_user, _pem())

        assert len(webpush_calls) == 1
        assert isinstance(webpush_calls[0]["vapid_private_key"], Vapid)

    def test_pem_with_escaped_newlines_from_env(
        self, app: Flask, subscribed_user: UserInfo, webpush_calls: list[dict[str, Any]]
    ) -> None:
        _send(app, subscribed_user, _pem().strip().replace("\n", "\\n"))

        assert len(webpush_calls) == 1
        assert isinstance(webpush_calls[0]["vapid_private_key"], Vapid)

    def test_base64url_key_is_passed_through_unchanged(
        self, app: Flask, subscribed_user: UserInfo, webpush_calls: list[dict[str, Any]]
    ) -> None:
        _send(app, subscribed_user, "dGVzdC1rZXk")

        assert webpush_calls[0]["vapid_private_key"] == "dGVzdC1rZXk"

    def test_invalid_pem_logs_once_and_sends_nothing(
        self,
        app: Flask,
        subscribed_user: UserInfo,
        webpush_calls: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.ERROR):
            _send(
                app,
                subscribed_user,
                "-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----",
            )

        assert webpush_calls == []
        assert sum("VAPID_PRIVATE_KEY_PEM" in r.getMessage() for r in caplog.records) == 1
