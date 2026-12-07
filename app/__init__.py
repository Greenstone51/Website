import logging
import os
from datetime import timedelta
import tempfile

from flask import Flask

from .config import LOG_FILE, FLASK_SECRET_KEY, SQLALCHEMY_DATABASE_URI, TEMP_DIR

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def create_app(config_overrides=None):
    os.makedirs(TEMP_DIR, exist_ok=True)
    tempfile.tempdir = TEMP_DIR

    # templates/ and static/ stay in the project root, next to run.py.
    app = Flask(
        __name__,
        template_folder=os.path.join(PROJECT_ROOT, "templates"),
        static_folder=os.path.join(PROJECT_ROOT, "static"),
    )
    # Keep application INFO messages visible in systemd/journald in production.
    app.logger.setLevel(logging.INFO)

    log_path = os.path.abspath(LOG_FILE)
    has_file_handler = any(
        isinstance(handler, logging.FileHandler)
        and os.path.abspath(handler.baseFilename) == log_path
        for handler in app.logger.handlers
    )
    if not has_file_handler:
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        ))
        app.logger.addHandler(file_handler)

    app.secret_key = FLASK_SECRET_KEY
    app.config.update(
        SQLALCHEMY_DATABASE_URI=SQLALCHEMY_DATABASE_URI,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower()
        in {"1", "true", "yes", "on"},
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )
    # Allow isolated test configuration (for example, an in-memory SQLite DB).
    if config_overrides:
        app.config.update(config_overrides)

    # Bind the SQLAlchemy instance to this Flask app.
    from .services.database import db
    db.init_app(app)

    # Create the database if it does not already exist.
    with app.app_context():
        from .services.database import models
        db.create_all()

    from .services import uploads
    app.config["UPLOAD_FOLDER"] = uploads.UPLOAD_FOLDER
    app.config["DOWNLOAD_FOLDER"] = uploads.DOWNLOAD_FOLDER
    # app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB
    uploads.ensure_upload_dirs()

    # Temporary, isolated MMAG upload feature (remove this registration to disable it).
    from .routes.mmag import mmag_bp
    app.register_blueprint(mmag_bp)

    from .routes.main import main_bp
    from app.routes.games import games_bp
    from app.routes.upload import upload_bp
    from app.routes.vpn51 import vpn51_bp
    from app.routes.admin import admin_bp
    from app.routes.ops import ops_bp, public_gameservers_bp
    from app.routes.public_system import public_system_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(games_bp)
    app.register_blueprint(upload_bp)
    app.register_blueprint(vpn51_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(ops_bp)
    app.register_blueprint(public_gameservers_bp)
    app.register_blueprint(public_system_bp)

    uploads.start_scheduled_cleanup()

    return app
