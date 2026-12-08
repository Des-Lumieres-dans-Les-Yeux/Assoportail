"""Flask extension instances.

All extensions are instantiated here without an app object and initialized
in the application factory (app/__init__.py). This pattern prevents circular
imports between blueprints and the application factory.
"""

import hashlib
import hmac
import ipaddress
import time
from datetime import UTC, datetime, timedelta

from flask_limiter import Limiter
from flask_login import LoginManager
from flask_login.config import (
    COOKIE_DURATION,
    COOKIE_HTTPONLY,
    COOKIE_NAME,
    COOKIE_SAMESITE,
    COOKIE_SECURE,
)
from flask_login.utils import decode_cookie, encode_cookie
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFProtect
from spectree import SecurityScheme, SecuritySchemeData, SpecTree

db = SQLAlchemy()
migrate = Migrate()


def _remember_hmac(body: str) -> str:
    """HMAC-SHA256 (clé SECRET_KEY) sur le corps d'un cookie « remember »."""
    from flask import current_app

    key = current_app.secret_key
    if not key:
        raise RuntimeError("SECRET_KEY is not set.")
    if isinstance(key, str):
        key = key.encode()
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def build_remember_cookie_value(user_id: str | int, session_version: int, issued_at: int) -> str:
    """Valeur signée du cookie « Se souvenir de moi ».

    Format ``<uid|digest>.<session_version>.<issued_at>.<hmac>`` : la première
    part est le uid signé de flask_login, le reste est couvert par un HMAC
    (SECRET_KEY) — le client ne peut ni le forger ni le modifier. Exposé pour
    les tests qui construisent un cookie émis à une date donnée.
    """
    body = f"{encode_cookie(str(user_id))}.{session_version}.{issued_at}"
    return f"{body}.{_remember_hmac(body)}"


def _verify_remember_cookie_value(value: str) -> tuple[str, int, int] | None:
    """Retourne ``(user_id, session_version, issued_at)`` si le cookie est
    correctement signé par le serveur, sinon ``None``."""
    parts = value.rsplit(".", 3)
    if len(parts) != 4:
        return None
    encoded_uid, version_s, issued_s, signature = parts
    body = f"{encoded_uid}.{version_s}.{issued_s}"
    if not hmac.compare_digest(_remember_hmac(body), signature):
        return None
    user_id = decode_cookie(encoded_uid)
    if user_id is None:
        return None
    try:
        return user_id, int(version_s), int(issued_s)
    except ValueError:
        return None


class VersionedLoginManager(LoginManager):
    """LoginManager dont le cookie « Se souvenir de moi » porte la version de
    session du compte.

    Revue 2026-12-06, défaut 1 : le cookie de flask_login (``uid|digest``) ne
    porte aucune information d'émission — un cookie émis avant un changement
    de mot de passe rouvrait une session contournant l'invalidation
    ``session_version``. La valeur ici est signée côté serveur (voir
    ``build_remember_cookie_value``) : un cookie dont la version diffère de la
    ``session_version`` courante du compte est refusé à la revalidation, et un
    cookie plus vieux que ``REMEMBER_COOKIE_DURATION`` est refusé côté serveur
    (et non seulement par le navigateur).

    shortcut: remplace deux méthodes privées de flask_login 0.6.3
    (``_set_cookie``, ``_load_user_from_remember_cookie``) — la bibliothèque
    n'expose aucun hook public pour la charge du cookie ; basculer dessus si
    une version future en expose un.
    """

    # AVERTISSEMENT (revue 2026-12-06, second passage, correction 6) :
    # ``_set_cookie`` et ``_load_user_from_remember_cookie`` ci-dessous sont
    # une copie fidèle des méthodes privées de flask_login 0.6.3 — la version
    # épinglée dans requirements.txt (Flask-Login==0.6.3). Toute mise à jour
    # de Flask-Login doit comparer ces deux méthodes à la nouvelle version
    # amont avant d'être acceptée.
    def _set_cookie(self, response):
        """Copie de ``_set_cookie`` (flask_login 0.6.3) avec la valeur versionnée."""
        from flask import current_app, session

        config = current_app.config
        cookie_name = config.get("REMEMBER_COOKIE_NAME", COOKIE_NAME)
        domain = config.get("REMEMBER_COOKIE_DOMAIN")
        path = config.get("REMEMBER_COOKIE_PATH", "/")
        secure = config.get("REMEMBER_COOKIE_SECURE", COOKIE_SECURE)
        httponly = config.get("REMEMBER_COOKIE_HTTPONLY", COOKIE_HTTPONLY)
        samesite = config.get("REMEMBER_COOKIE_SAMESITE", COOKIE_SAMESITE)

        if "_remember_seconds" in session:
            duration = timedelta(seconds=session["_remember_seconds"])
        else:
            duration = config.get("REMEMBER_COOKIE_DURATION", COOKIE_DURATION)
        if isinstance(duration, int):
            duration = timedelta(seconds=duration)

        version = session.get("session_version")
        if version is None:
            # Pas de tampon de session : impossible d'entitler ce cookie —
            # échec fermé (tous les chemins de connexion le posent).
            return

        response.set_cookie(
            cookie_name,
            value=build_remember_cookie_value(
                session["_user_id"], version, int(datetime.now(UTC).timestamp())
            ),
            expires=datetime.now(UTC) + duration,
            domain=domain,
            path=path,
            secure=secure,
            httponly=httponly,
            samesite=samesite,
        )

    def _load_user_from_remember_cookie(self, cookie):
        """Copie de la méthode amont (flask_login 0.6.3) + signatures, âge et
        version de session vérifiés avant de connecter qui que ce soit."""
        from flask import current_app, session
        from flask_login.signals import user_loaded_from_cookie

        parsed = _verify_remember_cookie_value(cookie)
        if parsed is None:
            return None
        user_id, version, issued_at = parsed

        duration = current_app.config.get("REMEMBER_COOKIE_DURATION", COOKIE_DURATION)
        if isinstance(duration, int):
            duration = timedelta(seconds=duration)
        if time.time() - issued_at > duration.total_seconds():
            return None

        user = self._user_callback(user_id) if self._user_callback else None
        if user is None:
            return None
        if user.session_version != version:
            # Cookie émis avant le dernier changement de mot de passe du
            # compte — refusé (revue 2026-12-06, défaut 1).
            return None

        session["_user_id"] = user_id
        session["_fresh"] = False
        # Les stubs typent current_app comme Flask ; _get_current_object() existe
        # à l'exécution (LocalProxy) — vérifié empiriquement (T3).
        user_loaded_from_cookie.send(
            current_app._get_current_object(),  # ty: ignore[missing-attribute]
            user=user,
        )
        return user


login_manager = VersionedLoginManager()
talisman = Talisman()

# OpenAPI / Swagger UI — servi sur /api/docs/swagger/ (CDN jsdelivr.net déjà autorisé par la CSP)
# mode="strict" : seules les routes décorées @spec.validate sont incluses dans la spec,
# ce qui empêche la fuite des 252 routes non-API vers /api/docs/openapi.json.
spec = SpecTree(
    "flask",
    title="DLDLY Portal API",
    version="v1",
    path="api/docs",
    mode="strict",
    annotations=False,
    security_schemes=[
        SecurityScheme(
            name="BearerAuth",
            data=SecuritySchemeData(
                type="http",
                scheme="bearer",
                bearerFormat="opaque",
                description="Token Bearer généré via `flask api-token`.",
            ),
        )
    ],
    security={"BearerAuth": []},
)


def _skip_limiter_if_bureau():
    """Skip rate limiting for bureau members."""
    from flask_login import current_user

    return (
        current_user.is_authenticated
        and hasattr(current_user, "is_bureau")
        and current_user.is_bureau
    )


# Plages de documentation (RFC 5737 IPv4, RFC 3849 IPv6) : Python les classe
# ``is_private``, mais ce sont des adresses d'exemple non routables — elles ne
# doivent jamais être considérées comme internes/confiantes.
_DOCUMENTATION_NETS = (
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("2001:db8::/32"),
)


def _is_private_ip(ip: str | None) -> bool:
    """Return True for loopback, link-local and RFC1918 private addresses."""
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if any(addr in net for net in _DOCUMENTATION_NETS):
        return False
    return addr.is_loopback or addr.is_link_local or addr.is_private or addr.is_reserved


def effective_client_ip() -> str | None:
    """Client IP to trust for security decisions (rate limits, IP gates).

    ``request.remote_addr`` is rewritten by ProxyFix from X-Forwarded-For,
    which a direct (unproxied) caller can forge. Trust the rewritten value
    only when the original socket peer is a private address (our reverse
    proxy); otherwise the caller connects directly and the original peer —
    captured in ``environ["_ORIGINAL_PEER"]`` before ProxyFix — is the only
    honest value.
    """
    from flask import request

    peer = request.environ.get("_ORIGINAL_PEER")
    if peer and not _is_private_ip(peer):
        return peer
    return request.remote_addr


def _limiter_key() -> str:
    # MD-8 (valeur de repli à la frontière) : "" est falsy → flask-limiter
    # journalise « Skipping limit » et saute le comptage, exactement comme
    # None aujourd'hui. Un repli non vide partagerait un bucket entre clients.
    return effective_client_ip() or ""


def token_route_limiter_key() -> str:
    """Rate-limit key of the public token routes: client address + token."""
    from flask import request

    token = (request.view_args or {}).get("token", "")
    return f"{request.remote_addr}:{token}"


limiter = Limiter(key_func=_limiter_key, default_limits_exempt_when=_skip_limiter_if_bureau)
csrf = CSRFProtect()

# Flask-Login settings
login_manager.login_view = "auth.login"  # type: ignore[assignment]
login_manager.login_message = "Veuillez vous connecter pour accéder à cette page."
login_manager.login_message_category = "warning"
