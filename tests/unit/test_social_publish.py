"""Publication sur les réseaux : une publication supprimée échoue avec une erreur claire."""

import pytest
from flask import Flask

import app.tasks.social as social

_CREDS = {
    "site_url": "https://wp.example",
    "username": "u",
    "app_password": "p",
    "page_id": "1",
    "page_access_token": "t",
    "ig_user_id": "1",
    "access_token": "t",
    "organization_id": "1",
}


@pytest.mark.parametrize("platform", ["wordpress", "facebook", "instagram", "linkedin"])
def test_publishing_a_deleted_post_raises_lookup_error(
    app: Flask, monkeypatch, platform: str
) -> None:
    monkeypatch.setattr(social, "_get_account_creds", lambda _platform: _CREDS)
    with app.app_context():
        with pytest.raises(LookupError, match="introuvable"):
            social._dispatch_publish(999_999, platform)
