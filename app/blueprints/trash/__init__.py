"""Trash blueprint — restore endpoint for the content trash panel."""

from flask import Blueprint

bp = Blueprint("trash", __name__, url_prefix="/trash")

from app.blueprints.trash import routes  # noqa: E402, F401
