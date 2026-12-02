import logging
import os

from flask import Flask

from config import FLASK_SECRET_KEY

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def create_app():
    # templates/ and static/ stay in the project root, next to run.py.
    app = Flask(
        __name__,
        template_folder=os.path.join(PROJECT_ROOT, 'templates'),
        static_folder=os.path.join(PROJECT_ROOT, 'static'),
    )
    # Keep application INFO messages visible in systemd/journald in production.
    app.logger.setLevel(logging.INFO)

    app.secret_key = FLASK_SECRET_KEY
    from datetime import timedelta
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes", "on"},
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )

    app.config["SQLALCHEMY_DATABASE_URI"] = SQLALCHEMY_DATABASE_URI

    # Bind the SQLAlchemy instance to this Flask app
    from app.services.database import db
    db.init_app(app)

    # Create the database it it doesn't already exist
    with app.app_context():
        from .services.database import models
        db.create_all()

    from app.services import uploads
    app.config['UPLOAD_FOLDER'] = uploads.UPLOAD_FOLDER
    app.config['DOWNLOAD_FOLDER'] = uploads.DOWNLOAD_FOLDER
    # app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100 MB
    uploads.ensure_upload_dirs()

    # Temporary, isolated MMAG upload feature (remove this registration to disable it).
    from mmag import mmag_bp
    app.register_blueprint(mmag_bp)

    from app.routes.main import main_bp
    from app.routes.games import games_bp
    from app.routes.upload import upload_bp
    from app.routes.vpn51 import vpn51_bp
    from app.routes.admin import admin_bp
    from app.routes.ops import ops_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(games_bp)
    app.register_blueprint(upload_bp)
    app.register_blueprint(vpn51_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(ops_bp)

    uploads.start_scheduled_cleanup()

    return app
