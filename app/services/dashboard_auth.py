"""File-backed operator password authentication."""
from __future__ import annotations

import os
import stat
from werkzeug.security import check_password_hash
from app.config import BASE_DIR

PASSWORD_HASH_PATH = os.path.join(BASE_DIR, "config", "ops_password.hash")


class DashboardAuthError(RuntimeError):
    """Raised when the local operator password hash is missing or unsafe."""


def read_password_hash():
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(PASSWORD_HASH_PATH, flags)
    except FileNotFoundError as error:
        raise DashboardAuthError(
            "Das Dashboard-Passwort ist noch nicht eingerichtet. "
            "Führe scripts/set_ops_password.py als Service-Benutzer aus."
        ) from error
    except OSError as error:
        raise DashboardAuthError("Die Passwortdatei kann nicht sicher geöffnet werden.") from error

    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise DashboardAuthError(
                "config/ops_password.hash muss eine reguläre Datei mit Berechtigungen 0600 sein."
            )
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            descriptor = -1
            value = handle.read(512).strip()
    finally:
        if descriptor >= 0:
            os.close(descriptor)

    if not value or len(value) > 500:
        raise DashboardAuthError("Die Passwortdatei enthält keinen gültigen Hash.")
    return value


def verify_dashboard_password(password):
    if not isinstance(password, str) or not password:
        return False
    stored_hash = read_password_hash()
    try:
        return check_password_hash(stored_hash, password)
    except (TypeError, ValueError):
        raise DashboardAuthError("Der gespeicherte Passwort-Hash ist ungültig.")
