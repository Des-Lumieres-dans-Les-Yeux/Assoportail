"""Trash blueprint routes — restore endpoint for the content trash panel.

Spec 2026-12-20-corbeille-contenu R5: a single POST route (CSRF, bureau
only) restoring a trashed document, social post image or guestbook entry.
HTMX submissions get the panel partial back; plain posts redirect. No
success flash on restore (MD-6) — errors flash visibly (MD-5).
"""

from __future__ import annotations

from flask import (
    abort,
    flash,
    has_request_context,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user

from app.blueprints.trash import bp
from app.decorators import bureau_required
from app.extensions import db
from app.models.center import CenterFeedback
from app.models.document import Document
from app.models.social import SocialPostImage
from app.services.trash import KIND_DOCUMENT, KIND_FEEDBACK, KIND_SOCIAL, get_trash_panel

# Restorable types → model (path parameter « type » of the unique route).
_KIND_MODELS = {
    KIND_DOCUMENT: Document,
    KIND_SOCIAL: SocialPostImage,
    KIND_FEEDBACK: CenterFeedback,
}


@bp.app_context_processor
def _navbar_trash_context() -> dict[str, object]:
    """Feed the navbar trash dropdown on every rendered page.

    ``trash_bump`` (set by the soft-delete routes) is consumed here so the
    one-shot pop animation and the sr-only announcement render exactly once
    on the first page load after a delete, and never replay (R11). The panel
    is computed for bureau users only, the sole audience of the trash (MD-2).

    Returns:
        Template context with ``trash_bump`` (name of the trashed item or
        None) and ``trash_panel`` (a :class:`app.services.trash.TrashPanel`
        for bureau users, None otherwise). Empty outside a request context.
    """
    if not has_request_context():
        return {}
    bump = session.pop("trash_bump", None)
    if not current_user.is_authenticated or not current_user.is_bureau:
        return {"trash_bump": bump, "trash_panel": None}
    return {"trash_bump": bump, "trash_panel": get_trash_panel()}


@bp.route("/restore/<string:kind>/<int:item_id>", methods=["POST"])
@bureau_required
def restore(kind: str, item_id: int):
    """Restore a trashed item by type and id (clears deleted_at/deleted_by_id)."""
    model = _KIND_MODELS.get(kind)
    if model is None:
        abort(404)

    obj = db.session.get(model, item_id)
    if obj is None:
        # MD-5: an image whose post was hard-deleted is gone for good.
        flash("Élément introuvable — restauration impossible.", "danger")
        return _restore_response()
    if obj.deleted_at is None:
        flash("Cet élément n'est pas dans la corbeille.", "info")
        return _restore_response()

    obj.deleted_at = None
    obj.deleted_by_id = None
    db.session.commit()
    return _restore_response()


def _restore_response():
    """Panel + out-of-band badge for HTMX submissions, redirect otherwise."""
    if "HX-Request" in request.headers:
        return render_template("trash/_restore.html", panel=get_trash_panel())
    return redirect(request.referrer or url_for("dashboard.index"))
