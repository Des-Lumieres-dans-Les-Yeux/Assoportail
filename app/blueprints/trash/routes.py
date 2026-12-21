"""Trash blueprint routes — restore endpoint for the content trash panel.

Spec 2026-12-20-corbeille-contenu R5: a single POST route (CSRF, bureau
only) restoring a trashed document, social post image or guestbook entry.
HTMX submissions get the panel partial back; plain posts redirect. No
success flash on restore (MD-6) — errors flash visibly (MD-5).
"""

from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for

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
    """Panel partial for HTMX submissions, redirect otherwise."""
    if "HX-Request" in request.headers:
        return render_template("trash/_panel.html", panel=get_trash_panel())
    return redirect(request.referrer or url_for("dashboard.index"))
