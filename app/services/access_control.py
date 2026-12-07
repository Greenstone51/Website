"""Central operator access control for the dashboard and gameservers views.

Today this authenticates a single shared operator password via a session flag.
Keeping the check behind these helpers makes it possible to swap in per-user
account authentication later without touching the view functions themselves.
"""
from __future__ import annotations

from functools import wraps

from flask import jsonify, redirect, request, session, url_for

OPERATOR_SESSION_KEY = "ops_authenticated"
LOGIN_ENDPOINT = "ops.login"
API_PATH_PREFIX = "/ops/api/"


def is_operator_authenticated():
    """Return True when the current session carries a valid operator session."""
    return bool(session.get(OPERATOR_SESSION_KEY))


def _is_api_request(path=None):
    path = request.path if path is None else path
    return path.startswith(API_PATH_PREFIX)


def unauthorized_response(*, api=None):
    """Build the response returned for unauthenticated requests."""
    if api is None:
        api = _is_api_request()
    if api:
        return jsonify({"success": False, "message": "Nicht angemeldet."}), 401
    return redirect(url_for(LOGIN_ENDPOINT))


def require_operator_access(*, endpoint=None, api=None):
    """Return a denial response, or ``None`` when access is granted.

    ``endpoint`` allows exempting public endpoints such as the login page.
    """
    if endpoint is not None and endpoint == LOGIN_ENDPOINT:
        return None
    if is_operator_authenticated():
        return None
    return unauthorized_response(api=api)


def require_gameserver_access(view):
    """Guard a gameservers view with the operator access check.

    The view stays free of authentication logic; replacing the shared password
    check with user-account authentication only requires changes in this module.
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        denied = require_operator_access(api=_is_api_request())
        if denied is not None:
            return denied
        return view(*args, **kwargs)

    return wrapper
