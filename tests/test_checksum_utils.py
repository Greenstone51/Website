"""Unit tests for the SHA-256 file helpers and non-blocking listing cache."""
import hashlib
import os
import tempfile
import time
import unittest

from app.services.checksums import file_sha256, get_or_schedule_file_sha256


class ChecksumTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "payload.bin")

    def tearDown(self):
        self.temp.cleanup()

    def test_hash_matches_standard_sha256(self):
        payload = b"Greenstone51 checksum test\x00payload" * 37
        with open(self.path, "wb") as handle:
            handle.write(payload)
        self.assertEqual(file_sha256(self.path), hashlib.sha256(payload).hexdigest())

    def test_cache_invalidates_after_file_replacement(self):
        with open(self.path, "wb") as handle:
            handle.write(b"first version")
        first = file_sha256(self.path)
        with open(self.path, "wb") as handle:
            handle.write(b"completely different second version")
        second = file_sha256(self.path)
        self.assertNotEqual(first, second)
        with open(self.path, "rb") as handle:
            self.assertEqual(second, hashlib.sha256(handle.read()).hexdigest())

    def test_symlink_is_not_hashed(self):
        with open(self.path, "wb") as handle:
            handle.write(b"target")
        link = os.path.join(self.temp.name, "linked.bin")
        try:
            os.symlink(self.path, link)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are not available in this test environment.")
        with self.assertRaises(OSError):
            file_sha256(link)

    def test_large_file_hash_is_scheduled_without_blocking(self):
        with open(self.path, "wb") as handle:
            handle.write(os.urandom(256 * 1024))
        digest, state = get_or_schedule_file_sha256(self.path)
        self.assertIn(state, {"pending", "ready"})
        deadline = time.monotonic() + 5
        while digest is None and time.monotonic() < deadline:
            time.sleep(0.02)
            digest, state = get_or_schedule_file_sha256(self.path)
        self.assertEqual(state, "ready")
        self.assertEqual(digest, file_sha256(self.path))


if __name__ == "__main__":
    unittest.main()
