"""Best-effort Linux metrics tests for missing interfaces and malformed readings."""
import unittest
from unittest import mock

from app.services import server_monitor


class ServerMonitorTests(unittest.TestCase):
    def test_memory_parser_reads_memavailable_and_swap(self):
        sample = (
            "MemTotal:       100000 kB\n"
            "MemFree:         10000 kB\n"
            "MemAvailable:    40000 kB\n"
            "SwapTotal:       20000 kB\n"
            "SwapFree:        15000 kB\n"
        )
        with mock.patch.object(server_monitor, "_read_text", return_value=sample):
            result = server_monitor._memory()
        self.assertTrue(result["available"])
        self.assertEqual(result["total_bytes"], 100000 * 1024)
        self.assertEqual(result["used_percent"], 60.0)
        self.assertEqual(result["swap_total_bytes"], 20000 * 1024)

    def test_memory_missing_proc_data_is_unavailable(self):
        with mock.patch.object(server_monitor, "_read_text", return_value=None):
            self.assertEqual(server_monitor._memory(), {"available": False})

    def test_temperature_parser_handles_millidegrees_and_invalid_values(self):
        self.assertEqual(server_monitor._temperature_value("42500\n"), 42.5)
        self.assertIsNone(server_monitor._temperature_value("not-a-number"))
        self.assertIsNone(server_monitor._temperature_value("900000"))

    def test_temperature_discovery_handles_absent_sensor_directories(self):
        with mock.patch.object(server_monitor.os, "listdir", side_effect=OSError("not available")):
            self.assertEqual(server_monitor._temperatures(), [])

    def test_diskstats_uses_linux_sector_counters(self):
        sample = "8 0 sda 10 0 20 0 5 0 40 0 0 0 0\n"
        with mock.patch.object(server_monitor, "_read_text", return_value=sample), \
             mock.patch.object(server_monitor.os.path, "exists", return_value=False):
            counters = server_monitor._disk_counters()
        self.assertEqual(counters["sda"], (10, 20, 5, 40))


if __name__ == "__main__":
    unittest.main()
