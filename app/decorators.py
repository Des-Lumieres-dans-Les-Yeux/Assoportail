"""Route access-control decorators.

Usage::

    from app.decorators import bureau_required, member_required

    @bp.route("/admin")
    @bureau_required
    def admin_page():
        ...
"""

from collections.abc import Callable
from functools import wraps

from flask import abort
from flask_login import current_user, login_required

from app.models.user import UserPermission


def bureau_required(f: Callable) -> Callable:
    """Restrict a view to users with the ``bureau`` role.

    Redirects unauthenticated users to the login page (via ``@login_required``).
    Returns HTTP 403 for authenticated members without bureau privileges.
    """

    @wraps(f)
    @login_required
    def decorated(*args: object, **kwargs: object) -> object:
        if not current_user.is_bureau:
            abort(403)
        return f(*args, **kwargs)

    decorated._access_controlled = True  # type: ignore[attr-defined]
    return decorated


def permission_required(permission: UserPermission) -> Callable:
    """Restrict a view to users with a specific granular permission.

    Bureau members always have access.
    Members must have the required permission in their ``permissions`` list.
    """

    def decorator(f: Callable) -> Callable:
        @wraps(f)
        @login_required
        def decorated(*args: object, **kwargs: object) -> object:
            if not current_user.is_active or not current_user.has_permission(permission):
                abort(403)
            return f(*args, **kwargs)

        decorated._access_controlled = True  # type: ignore[attr-defined]
        return decorated

    return decorator


def any_permission_required(*permissions: UserPermission) -> Callable:
    """Restrict a view to users holding at least one of the given permissions.

    Bureau members always have access. The view is allowed for any member who
    has at least one of the requested granular permissions.
    """

    def decorator(f: Callable) -> Callable:
        @wraps(f)
        @login_required
        def decorated(*args: object, **kwargs: object) -> object:
            if not current_user.is_active:
                abort(403)
            if not (
                current_user.is_bureau or any(current_user.has_permission(p) for p in permissions)
            ):
                abort(403)
            return f(*args, **kwargs)

        decorated._access_controlled = True  # type: ignore[attr-defined]
        return decorated

    return decorator


# Code object of flask_login's ``decorated_view``: every view wrapped by
# ``login_required`` (directly or through the decorators above) carries it
# somewhere in its ``__wrapped__`` chain.
_LOGIN_REQUIRED_CODE = login_required(lambda: None).__code__


def view_requires_login(view: Callable | None) -> bool:
    """Return True when *view* is protected by ``login_required``.

    Walks the ``functools.wraps`` chain (rate limiter, Talisman and our own
    decorators all keep it), so a route that needs no login (token links,
    vitrine, login page…) is told apart from a route reserved to accounts.
    """
    seen: set[int] = set()
    fn = view
    while fn is not None and id(fn) not in seen:
        seen.add(id(fn))
        if getattr(fn, "__code__", None) is _LOGIN_REQUIRED_CODE:
            return True
        fn = getattr(fn, "__wrapped__", None)
    return False


def view_is_access_controlled(view: Callable | None) -> bool:
    """True quand *view* passe par ``bureau_required``, ``permission_required``
    ou ``any_permission_required`` (droit vérifié, pas seulement la connexion)."""
    seen: set[int] = set()
    fn = view
    while fn is not None and id(fn) not in seen:
        seen.add(id(fn))
        if getattr(fn, "_access_controlled", False):
            return True
        fn = getattr(fn, "__wrapped__", None)
    return False


def member_required(f: Callable) -> Callable:
    """Restrict a view to active, authenticated members.

    Redirects unauthenticated users to the login page.
    Returns HTTP 403 for authenticated but inactive accounts.
    """

    @wraps(f)
    @login_required
    def decorated(*args: object, **kwargs: object) -> object:
        if not current_user.is_active:
            abort(403)
        return f(*args, **kwargs)

    return decorated
