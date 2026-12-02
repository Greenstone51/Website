"""Authenticated operator dashboard routes with CSRF protection."""
from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from app.services.dashboard_auth import DashboardAuthError, verify_dashboard_password
from app.services.gameservers import (
    GameServerConfigError,
    control_gameserver,
    get_gameserver_logs,
    get_gameservers,
)
from app.services.server_monitor import get_system_metrics

ops_bp = Blueprint("ops", __name__, url_prefix="/ops")
_LOGIN_ATTEMPTS = defaultdict(deque)
_LOGIN_WINDOW_SECONDS = 900
_LOGIN_MAX_ATTEMPTS = 5


def _new_csrf_token():
    token = session.get("ops_csrf")
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session["ops_csrf"] = token
    return token


def _login_csrf_token():
    token = session.get("ops_login_csrf")
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session["ops_login_csrf"] = token
    return token


def _csrf_valid():
    supplied = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
    expected = session.get("ops_csrf", "")
    return (
        isinstance(supplied, str)
        and isinstance(expected, str)
        and len(expected) >= 32
        and hmac.compare_digest(supplied, expected)
    )


def _client_key():
    # Do not trust X-Forwarded-For here; configure proxy trust independently.
    return request.remote_addr or "unknown"


def _login_locked():
    now = time.monotonic()
    attempts = _LOGIN_ATTEMPTS[_client_key()]
    while attempts and now - attempts[0] > _LOGIN_WINDOW_SECONDS:
        attempts.popleft()
    return len(attempts) >= _LOGIN_MAX_ATTEMPTS


def _record_login_failure():
    attempts = _LOGIN_ATTEMPTS[_client_key()]
    now = time.monotonic()
    while attempts and now - attempts[0] > _LOGIN_WINDOW_SECONDS:
        attempts.popleft()
    attempts.append(now)


@ops_bp.before_request
def require_operator_login():
    if request.endpoint == "ops.login":
        return None
    if not session.get("ops_authenticated"):
        if request.path.startswith("/ops/api/"):
            return jsonify({"success": False, "message": "Nicht angemeldet."}), 401
        return redirect(url_for("ops.login"))
    return None


@ops_bp.after_request
def prevent_dashboard_caching(response):
    response.headers["Cache-Control"] = "no-store, private, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@ops_bp.route("", methods=["GET"])
@ops_bp.route("/", methods=["GET"])
def dashboard_root():
    return redirect(url_for("ops.system_page"))


@ops_bp.route("/login", methods=["GET", "POST"])
def login():
    from app.services.dashboard_auth import read_password_hash

    if session.get("ops_authenticated") and request.method == "GET":
        return redirect(url_for("ops.system_page"))
    error = None
    try:
        read_password_hash()
    except DashboardAuthError as problem:
        error = str(problem)

    csrf_token = _login_csrf_token()
    if request.method == "POST":
        if _login_locked():
            return render_template(
                "ops_login.html",
                error="Zu viele Anmeldeversuche. Bitte 15 Minuten warten.",
                csrf_token=csrf_token,
            ), 429

        supplied = request.form.get("csrf_token", "")
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied, csrf_token):
            error = "Die Sitzung ist abgelaufen. Bitte lade die Seite neu."
        else:
            try:
                valid = verify_dashboard_password(request.form.get("password", ""))
            except DashboardAuthError as problem:
                error = str(problem)
                valid = False
            if valid:
                session["ops_authenticated"] = True
                session.pop("ops_login_csrf", None)
                session["ops_csrf"] = secrets.token_urlsafe(32)
                session.permanent = True
                return redirect(url_for("ops.system_page"))
            _record_login_failure()
            if error is None:
                error = "Anmeldung fehlgeschlagen."

    return render_template(
        "ops_login.html", error=error, csrf_token=_login_csrf_token()
    )


@ops_bp.route("/system")
def system_page():
    return render_template("ops_system.html", csrf_token=_new_csrf_token())


@ops_bp.route("/gameservers")
def gameservers_page():
    return render_template("ops_gameservers.html", csrf_token=_new_csrf_token())


@ops_bp.route("/api/system", methods=["GET"])
def api_system():
    try:
        return jsonify({"success": True, "metrics": get_system_metrics()})
    except Exception:
        from flask import current_app
        current_app.logger.exception("Could not collect system dashboard metrics.")
        return jsonify({"success": False, "message": "Systemmetriken konnten nicht gelesen werden."}), 503


@ops_bp.route("/api/gameservers", methods=["GET"])
def api_gameservers():
    try:
        return jsonify({"success": True, **get_gameservers()})
    except GameServerConfigError as error:
        return jsonify({"success": False, "message": str(error), "servers": []}), 503


@ops_bp.route("/api/gameservers/<server_id>/logs", methods=["GET"])
def api_gameserver_logs(server_id):
    try:
        return jsonify({"success": True, **get_gameserver_logs(server_id)})
    except KeyError as error:
        return jsonify({"success": False, "message": str(error)}), 404
    except (RuntimeError, GameServerConfigError, ValueError) as error:
        return jsonify({"success": False, "message": str(error)}), 503


@ops_bp.route("/api/gameservers/<server_id>/<action>", methods=["POST"])
def api_gameserver_action(server_id, action):
    if not _csrf_valid():
        return jsonify({"success": False, "message": "Ungültiges Sicherheitstoken."}), 403
    try:
        return jsonify(control_gameserver(server_id, action))
    except KeyError as error:
        return jsonify({"success": False, "message": str(error)}), 404
    except (RuntimeError, GameServerConfigError, ValueError) as error:
        return jsonify({"success": False, "message": str(error)}), 400


@ops_bp.route("/logout", methods=["POST"])
def logout():
    if not _csrf_valid():
        return jsonify({"success": False, "message": "Ungültiges Sicherheitstoken."}), 403
    session.pop("ops_authenticated", None)
    session.pop("ops_csrf", None)
    return redirect(url_for("ops.login"))
