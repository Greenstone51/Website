"""Smoke tests for the Flask application factory and route registration."""
from unittest.mock import patch

from app import create_app
from app.services.database import db
from app.services import uploads


def test_factory_registers_public_and_protected_blueprints():
    with (
        patch.object(db, "create_all"),
        patch.object(uploads, "ensure_upload_dirs"),
        patch.object(uploads, "start_scheduled_cleanup"),
    ):
        app = create_app({
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        })

    rules = {
        (rule.rule, method)
        for rule in app.url_map.iter_rules()
        for method in rule.methods
    }

    required_routes = {
        ("/", "GET"),
        ("/minecraft", "GET"),
        ("/satisfactory", "GET"),
        ("/openlane", "GET"),
        ("/upload", "GET"),
        ("/download/file/<path:filename>", "GET"),
        ("/multimedia-download", "GET"),
        ("/mmag", "GET"),
        ("/mmag/chunk/start", "POST"),
        ("/vpn51", "GET"),
        ("/vpn51/api/qrcode", "GET"),
        ("/ops/login", "GET"),
        ("/ops/api/gameservers", "GET"),
    }
    assert required_routes <= rules


def test_application_uses_project_root_template_and_static_directories():
    with (
        patch.object(db, "create_all"),
        patch.object(uploads, "ensure_upload_dirs"),
        patch.object(uploads, "start_scheduled_cleanup"),
    ):
        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})

    assert app.template_folder.endswith("/templates")
    assert app.static_folder.endswith("/static")
