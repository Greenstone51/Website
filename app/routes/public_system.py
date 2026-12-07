"""Public host health endpoint exposing only sanitized, coarse metrics."""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template, request

from app.services.server_monitor import get_public_system_metrics

public_system_bp = Blueprint("public_system", __name__, url_prefix="/system")


@public_system_bp.after_request
def set_public_response_headers(response):
    # Only the JSON payload is shareable; the HTML shell must stay fresh.
    if request.endpoint == "public_system.metrics":
        response.headers["Cache-Control"] = "public, max-age=15"
    else:
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@public_system_bp.route("", methods=["GET"])
@public_system_bp.route("/", methods=["GET"])
def system_page():
    """Unauthenticated landing page; it renders no host identifiers itself."""
    return render_template("system_public.html")


@public_system_bp.route("/metrics", methods=["GET"])
def metrics():
    try:
        return jsonify({"success": True, "metrics": get_public_system_metrics()})
    except Exception:
        current_app.logger.exception("Could not collect public system metrics.")
        return jsonify({
            "success": False,
            "message": "Systemmetriken sind derzeit nicht verfügbar.",
        }), 503
