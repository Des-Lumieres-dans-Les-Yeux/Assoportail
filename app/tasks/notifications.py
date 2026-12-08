"""Celery tasks — transactional notification emails."""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="tasks.send_activation_email",
    bind=True,
    max_retries=2,
    time_limit=60,
    soft_time_limit=50,
)
def send_activation_email_task(self, user_id: int) -> dict:
    """Mint an activation token for *user_id* and email the link.

    The token is minted here rather than at request time so that the task
    queue never holds it. A retry mints a new token, superseding the link
    of the failed attempt.
    """
    from app.extensions import db
    from app.models.user import User
    from app.services.activation import mint_token
    from app.services.mailer import _deliver, compose_activation_email
    from app.tasks.utils import portal_url

    user = db.session.get(User, user_id)
    if user is None:
        return {"status": "error", "error": f"User {user_id} introuvable."}
    token = mint_token(user)
    url = portal_url("auth.activate", token=token)
    if url is None:
        db.session.rollback()
        return {"status": "error", "error": "TASK_BASE_URL non configurée."}
    db.session.commit()

    subject, body = compose_activation_email(user.email, user.full_name, url)
    try:
        _deliver(user.email, subject, body)
    except Exception as exc:
        logger.exception("Failed to send activation email to user #%d", user_id)
        raise self.retry(exc=exc, countdown=30) from exc

    return {"status": "ok", "user_id": user_id}


@shared_task(
    name="tasks.send_password_reset_email",
    bind=True,
    max_retries=2,
    time_limit=60,
    soft_time_limit=50,
)
def send_password_reset_task(self, user_id: int) -> dict:
    """Mint a single-use password reset link for *user_id* and email it.

    Like the activation link, the token is minted here and never travels
    through the task queue. Recording its hash invalidates every earlier
    reset link and any pending activation link.
    """
    import hashlib

    from app.blueprints.auth.routes import _generate_reset_token
    from app.extensions import db
    from app.models.user import User
    from app.services.activation import consume
    from app.services.mailer import send_password_reset_email
    from app.tasks.utils import portal_url

    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        return {"status": "error", "error": f"User {user_id} introuvable ou inactif."}
    token = _generate_reset_token(user.id)
    reset_url = portal_url("auth.reset_password", token=token)
    if reset_url is None:
        return {"status": "error", "error": "TASK_BASE_URL non configurée."}
    user.reset_token_hash = hashlib.sha256(token.encode()).hexdigest()
    consume(user)
    db.session.commit()

    try:
        send_password_reset_email(user.email, user.full_name, reset_url)
    except Exception as exc:
        logger.exception("Failed to send password reset email to user #%d", user_id)
        raise self.retry(exc=exc, countdown=30) from exc

    return {"status": "ok", "user_id": user_id}


@shared_task(
    name="tasks.notify_task_assigned",
    bind=True,
    max_retries=2,
    time_limit=60,
    soft_time_limit=50,
)
def notify_task_assigned(self, task_id: int, assigner_name: str) -> dict:
    """Notify task assignee by email and push notification."""
    from flask import url_for

    from app.extensions import db
    from app.models.task import Task
    from app.models.user import User
    from app.services.mailer import send_task_assigned_email

    task = db.session.get(Task, task_id)
    if task is None:
        return {"status": "error", "error": f"Task {task_id} introuvable."}

    if not task.assigned_to_id:
        return {"status": "skip", "reason": "no assignee"}

    assignee = db.session.get(User, task.assigned_to_id)
    if not assignee or not assignee.email:
        return {"status": "skip", "reason": "no assignee email"}

    portal_url = url_for("tasks.detail", task_id=task.id, _external=True)
    try:
        send_task_assigned_email(
            to_email=assignee.email,
            full_name=assignee.full_name,
            task_title=task.title,
            task_description=task.description,
            assigner_name=assigner_name,
            portal_url=portal_url,
        )
    except Exception as exc:
        logger.exception("Failed to send task assignment email for task #%d", task_id)
        raise self.retry(exc=exc, countdown=30) from exc

    try:
        from app.services.push import send_push_notification

        task_url = url_for("tasks.detail", task_id=task.id)
        send_push_notification(
            user_ids=[task.assigned_to_id],
            title="Tâche assignée",
            body=task.title,
            url=task_url,
        )
    except Exception:
        logger.exception("Failed to send push notification for task #%d", task_id)

    return {"status": "ok", "task_id": task_id}
