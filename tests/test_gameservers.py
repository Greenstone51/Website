"""Security and allowlist tests for local systemd game-server management."""
import json
import os
import tempfile
import unittest
from unittest import mock
from subprocess import CompletedProcess

from app.services import gameservers


class GameServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config_path = os.path.join(self.temp.name, "gameservers.json")
        self.config_patch = mock.patch.object(gameservers, "CONFIG_PATH", self.config_path)
        self.config_patch.start()
        self.write_config([{
            "id": "minecraft",
            "name": "Minecraft",
            "unit": "minecraft-server.service",
            "description": "Test server",
        }])

    def tearDown(self):
        self.config_patch.stop()
        self.temp.cleanup()

    def write_config(self, servers):
        with open(self.config_path, "w", encoding="utf-8") as handle:
            json.dump({"servers": servers}, handle)

    def test_configured_unit_is_returned(self):
        configured, found = gameservers._read_config()
        self.assertTrue(found)
        self.assertEqual(configured[0]["unit"], "minecraft-server.service")

    def test_invalid_unit_or_shell_argument_is_rejected(self):
        self.write_config([{
            "id": "minecraft",
            "name": "Minecraft",
            "unit": "minecraft.service;touch /tmp/pwned",
        }])
        with self.assertRaises(gameservers.GameServerConfigError):
            gameservers._read_config()

    def test_action_is_limited_to_fixed_systemctl_arguments(self):
        completed = CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(gameservers.os, "geteuid", return_value=1000), \
             mock.patch.object(gameservers, "_run", return_value=completed) as run:
            result = gameservers.control_gameserver("minecraft", "restart")
        run.assert_called_once_with(
            [gameservers._SUDO, "-n", gameservers._SYSTEMCTL,
             "restart", "minecraft-server.service"],
            timeout=20,
        )
        self.assertTrue(result["success"])

    def test_arbitrary_action_is_rejected_before_systemctl(self):
        with mock.patch.object(gameservers, "_run") as run:
            with self.assertRaises(ValueError):
                gameservers.control_gameserver("minecraft", "status;id")
            run.assert_not_called()

    def test_unknown_server_id_is_rejected(self):
        with self.assertRaises(KeyError):
            gameservers.control_gameserver("not-configured", "start")


if __name__ == "__main__":
    unittest.main()
