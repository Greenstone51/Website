"""Allowlisted systemd game-server inspection and control."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from typing import Any

from app.config import BASE_DIR

CONFIG_PATH = os.path.join(BASE_DIR, "config", "gameservers.json")
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
UNIT_PATTERN = re.compile(r"^[A-Za-z0-9_.@:-]{1,128}\.service$")
_ALLOWED_ACTIONS = {"start", "stop", "restart"}
_SYSTEMCTL = "/usr/bin/systemctl"
_SUDO = "/usr/bin/sudo"
_JOURNALCTL = "/usr/bin/journalctl"


class GameServerConfigError(RuntimeError):
    pass


def _read_config():
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(CONFIG_PATH, flags)
    except FileNotFoundError:
        return [], False
    except OSError as error:
        raise GameServerConfigError("config/gameservers.json konnte nicht sicher geöffnet werden.") from error

    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise GameServerConfigError("Die Gameserver-Konfiguration ist keine reguläre Datei.")
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            descriptor = -1
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise GameServerConfigError("config/gameservers.json konnte nicht gelesen werden.") from error
    finally:
        if descriptor >= 0:
            os.close(descriptor)

    if not isinstance(payload, dict) or not isinstance(payload.get("servers"), list):
        raise GameServerConfigError("Die Konfiguration muss ein Objekt mit einem servers-Array sein.")

    output, seen_ids, seen_units = [], set(), set()
    for entry in payload["servers"]:
        if not isinstance(entry, dict):
            raise GameServerConfigError("Jeder Gameserver-Eintrag muss ein JSON-Objekt sein.")
        server_id = entry.get("id")
        name = entry.get("name")
        unit = entry.get("unit")
        description = entry.get("description", "")
        if (
            not isinstance(server_id, str) or not ID_PATTERN.fullmatch(server_id)
            or not isinstance(name, str) or not name.strip() or len(name) > 80
            or not isinstance(unit, str) or not UNIT_PATTERN.fullmatch(unit)
            or not isinstance(description, str) or len(description) > 240
        ):
            raise GameServerConfigError("Ungültiger Gameserver-Eintrag; ID, Name oder .service-Unit prüfen.")
        if server_id in seen_ids or unit in seen_units:
            raise GameServerConfigError("Gameserver-IDs und systemd-Units müssen eindeutig sein.")
        seen_ids.add(server_id)
        seen_units.add(unit)
        output.append({
            "id": server_id, "name": name.strip(), "unit": unit,
            "description": description.strip(),
        })
    if len(output) > 20:
        raise GameServerConfigError("Es können höchstens 20 Gameserver konfiguriert werden.")
    return output, True


def _run(command, timeout=8):
    return subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )


def _systemctl_command(*args):
    if os.geteuid() == 0:
        return [_SYSTEMCTL, *args]
    return [_SUDO, "-n", _SYSTEMCTL, *args]


def _server_by_id(server_id):
    servers, _ = _read_config()
    for server in servers:
        if server["id"] == server_id:
            return server
    raise KeyError("Unbekannter Gameserver.")


def _properties(stdout):
    values = {}
    for line in stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def get_gameservers():
    servers, configured = _read_config()
    result_list = []
    for server in servers:
        try:
            result = _run(_systemctl_command(
                "show", server["unit"], "--no-pager",
                "--property=LoadState,ActiveState,SubState,MainPID,ActiveEnterTimestamp",
            ))
            if result.returncode == 0:
                values = _properties(result.stdout)
                result_list.append({
                    **server,
                    "load_state": values.get("LoadState", "unknown"),
                    "active_state": values.get("ActiveState", "unknown"),
                    "sub_state": values.get("SubState", "unknown"),
                    "main_pid": int(values.get("MainPID", "0") or "0"),
                    "active_since": values.get("ActiveEnterTimestamp", ""),
                    "error": None,
                })
            else:
                result_list.append({**server, "active_state": "unknown",
                                    "sub_state": "unknown", "error": "systemd-Status konnte nicht gelesen werden."})
        except (OSError, subprocess.TimeoutExpired, ValueError):
            result_list.append({**server, "active_state": "unknown",
                                "sub_state": "unknown", "error": "systemctl ist nicht verfügbar oder hat nicht geantwortet."})
    return {
        "configured": configured, "servers": result_list,
        "message": None if configured else "Noch keine Gameserver in config/gameservers.json eingetragen.",
    }


def control_gameserver(server_id, action):
    if action not in _ALLOWED_ACTIONS:
        raise ValueError("Erlaubte Aktionen: start, stop, restart.")
    server = _server_by_id(server_id)
    try:
        result = _run(_systemctl_command(action, server["unit"]), timeout=20)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("systemctl hat das Zeitlimit überschritten.") from error
    except OSError as error:
        raise RuntimeError("systemctl oder sudo ist nicht verfügbar.") from error
    if result.returncode != 0:
        raise RuntimeError("Aktion fehlgeschlagen. systemd-/sudo-Berechtigungen prüfen.")
    return {"success": True, "message": f"{server['name']}: {action} an systemd übergeben."}


def get_gameserver_logs(server_id, lines=80):
    server = _server_by_id(server_id)
    lines = max(1, min(int(lines), 200))
    try:
        result = _run([
            _JOURNALCTL, "--unit", server["unit"], "--lines", str(lines),
            "--no-pager", "--output=short-iso",
        ])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("journalctl ist nicht verfügbar oder hat nicht geantwortet.") from error
    if result.returncode != 0:
        raise RuntimeError("Logs konnten nicht gelesen werden. Journal-Berechtigungen prüfen.")
    return {"server_id": server_id, "unit": server["unit"], "logs": result.stdout[-32000:]}
