"""Clé de limitation des routes publiques à jeton : adresse cliente + jeton de l'URL."""

import pytest
from flask import Flask

from app.extensions import token_route_limiter_key


@pytest.mark.parametrize(
    "path",
    ["/centers/feedback/jeton-centre", "/machines/m/jeton-centre/panne"],
)
def test_key_combines_client_address_and_url_token(app: Flask, path: str) -> None:
    with app.test_request_context(path, environ_base={"REMOTE_ADDR": "203.0.113.5"}):
        assert token_route_limiter_key() == "203.0.113.5:jeton-centre"
