"""Account activation by link (spec 2026-12-05-auth-lot1, MD-1).

Bureau-created and bureau-reset accounts carry no usable password: a
single-use, 24 h activation token is emailed, and only its SHA-256 hash
is stored — the plaintext token never reaches the task queue nor the
database.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta

from app.extensions import db
from app.models.user import User

logger = logging.getLogger(__name__)

ACTIVATION_TOKEN_TTL = timedelta(hours=24)


def mint_token(user: User) -> str:
    """Mint a fresh single-use activation token for *user* (stored as hash only).

    Any previously issued token is superseded: only the newest hash matches.
    """
    token = secrets.token_urlsafe(32)
    user.activation_token_hash = hashlib.sha256(token.encode()).hexdigest()
    user.activation_token_expires_at = datetime.now(UTC) + ACTIVATION_TOKEN_TTL
    return token


def find_user(token: str) -> User | None:
    """Return the active user owning a valid, unexpired activation token.

    Returns None for unknown, expired or already-used tokens alike — callers
    must give every failure the same generic answer (no account enumeration).
    """
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    user = db.session.execute(
        db.select(User).filter(User.activation_token_hash == token_hash)
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    expires_at = user.activation_token_expires_at
    if expires_at is None or expires_at < datetime.now(UTC):
        return None
    return user


def consume(user: User) -> None:
    """Invalidate the activation token of *user* (used or superseded)."""
    user.activation_token_hash = None
    user.activation_token_expires_at = None


def queue_activation_email(user: User) -> bool:
    """Mint a token and queue the pre-composed activation email.

    The email is composed here, at request time; the queue only ever holds
    the ready-to-send message. Returns False (nothing queued) when
    TASK_BASE_URL is not configured — the link is never built on the
    request address (MD-4) — or when the task broker raises (revue
    2026-12-06, second passage, correction 3 : une panne du courtier ne
    doit pas transformer la page en erreur 500). Les appelants traitent
    les deux échecs de la même façon : aucun compte créé ou réinitialisé.
    """
    from app.services.mailer import compose_activation_email
    from app.tasks.notifications import send_email_task
    from app.tasks.utils import portal_url

    token = mint_token(user)
    url = portal_url("auth.activate", token=token)
    if url is None:
        return False
    subject, body = compose_activation_email(user.email, user.full_name, url)
    try:
        send_email_task.delay(user.email, subject, body)
    except Exception:
        logger.exception("Could not queue the activation email for %s — broker failure", user.email)
        return False
    return True
