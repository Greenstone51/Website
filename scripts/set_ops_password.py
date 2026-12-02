#!/usr/bin/env python3
"""Create or replace the operator dashboard password hash (interactive)."""
from __future__ import annotations

import getpass
import os
import pathlib
import sys
import tempfile

try:
    from werkzeug.security import generate_password_hash
except ImportError:
    raise SystemExit("Werkzeug ist nicht installiert. Aktiviere die Projekt-venv und wiederhole den Aufruf.")

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"
DESTINATION = CONFIG_DIR / "ops_password.hash"


def main() -> int:
    password = getpass.getpass("Neues Dashboard-Passwort (mindestens 14 Zeichen): ")
    confirmation = getpass.getpass("Passwort wiederholen: ")
    if len(password) < 14:
        print("Fehler: Das Passwort muss mindestens 14 Zeichen lang sein.", file=sys.stderr)
        return 2
    if password != confirmation:
        print("Fehler: Die Passwörter stimmen nicht überein.", file=sys.stderr)
        return 2

    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    password_hash = generate_password_hash(password, method="scrypt")
    descriptor, temporary_name = tempfile.mkstemp(prefix=".ops-password-", dir=CONFIG_DIR)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(password_hash + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, DESTINATION)
        os.chmod(DESTINATION, 0o600)
        directory_fd = os.open(CONFIG_DIR, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise

    print("Dashboard-Passworthash sicher gespeichert: config/ops_password.hash")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
