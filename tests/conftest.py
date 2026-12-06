"""Shared test environment: set safe defaults before importing app modules."""
import os

os.environ.setdefault("FLASK_SECRET_KEY", "test-only-secret-" + ("x" * 96))
os.environ.setdefault("UPLOAD_AGE_CLEANUP_ENABLED", "false")
