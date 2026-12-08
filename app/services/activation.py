"""Account activation by link.

Bureau-created and bureau-reset accounts carry no usable password: a
single-use, 24 h activation token is emailed, and only its SHA-256 hash
is stored. The worker that sends the email mints the token: the task
queue carries only the user id, the database only the hash.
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
    """Queue the activation email of *user*, already committed to the database.

    Returns False, nothing queued, when TASK_BASE_URL is not configured (the
    link is never built on the request address) or when the task broker
    fails. Callers then undo the account creation or reset.
    """
    from flask import current_app

    from app.tasks.notifications import send_activation_email_task

    if not (current_app.config.get("TASK_BASE_URL") or "").strip():
        logger.error("TASK_BASE_URL is not set — activation email for %s not queued", user.email)
        return False
    try:
        send_activation_email_task.delay(user.id)
    except Exception:
        logger.exception("Could not queue the activation email for %s — broker failure", user.email)
        return False
    return True
