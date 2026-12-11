"""Celery task: periodic HelloAsso membership sync."""

import logging

from celery import shared_task
from flask import current_app

logger = logging.getLogger(__name__)


@shared_task(name="tasks.sync_helloasso")
def sync_helloasso() -> str:
    """Fetch new HelloAsso orders and import memberships then donations.

    Scheduled via Celery beat (interval configurable in config).
    Runs inside the Flask application context so the service can
    access the database via SQLAlchemy.

    Spec 2026-12-11-helloasso-p3-dons MD-7 : adhésions PUIS dons sous les
    mêmes gardes (credentials, ``sync_enabled``) ; résumé combiné.

    Returns:
        Human-readable summary string (logged by Celery).
    """
    from app.models.helloasso import HelloAssoSettings
    from app.services.helloasso import sync_helloasso_donations, sync_helloasso_memberships

    client_id: str = current_app.config.get("HELLOASSO_CLIENT_ID", "")
    client_secret: str = current_app.config.get("HELLOASSO_CLIENT_SECRET", "")
    org_slug: str = current_app.config.get("HELLOASSO_ORGANIZATION_SLUG", "")

    if not client_id or not client_secret or not org_slug:
        logger.warning("HelloAsso credentials not configured — skipping sync")
        return "skipped: credentials missing"

    # Spec P2b-1 R8 : les réglages métier vivent dans le portail (décision
    # 2-a). Pas de ligne settings → activé (rétrocompatibilité).
    if not HelloAssoSettings.get().sync_enabled:
        logger.warning("HelloAsso : synchro désactivée dans les réglages portail — skipping sync")
        return "skipped: sync disabled in portal settings"

    try:
        count = sync_helloasso_memberships(client_id, client_secret, org_slug)
        donations = sync_helloasso_donations(client_id, client_secret, org_slug)
        result = f"imported {count} new membership(s), {donations} donation(s)"
        logger.info("HelloAsso sync: %s", result)
        return result
    except Exception:
        logger.exception("HelloAsso sync failed")
        raise
