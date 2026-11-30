"""Regression tests for direct, range-capable large file downloads."""
import os
import tempfile
import unittest

os.environ.setdefault("FLASK_SECRET_KEY", "unit-test-key-" * 8)
os.environ["UPLOAD_AGE_CLEANUP_ENABLED"] = "false"

# app.py imports these settings with "from config import *". Disable the cleanup
# thread for this test process even when another test imported config first.
import config
config.UPLOAD_AGE_CLEANUP_ENABLED = False

from app import app


class LargeFileDownloadTests(unittest.TestCase):
    LARGE_FILE_SIZE = 19 * 1024 ** 3

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_download_folder = app.config["DOWNLOAD_FOLDER"]
        app.config["DOWNLOAD_FOLDER"] = self.temp_dir.name
        self.client = app.test_client()

        self.large_file = os.path.join(self.temp_dir.name, "large.mp4")
        try:
            # A sparse file exercises 19 GiB metadata/range handling without
            # allocating 19 GiB of test data or filling the test disk.
            with open(self.large_file, "wb") as file:
                file.truncate(self.LARGE_FILE_SIZE)
        except OSError as error:
            self.temp_dir.cleanup()
            self.skipTest(f"Sparse 19 GiB test file is not supported: {error}")

    def tearDown(self):
        app.config["DOWNLOAD_FOLDER"] = self.previous_download_folder
        self.temp_dir.cleanup()

    def test_head_reports_19_gib_size_without_sending_file_body(self):
        response = self.client.head("/download/file/large.mp4")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_length, self.LARGE_FILE_SIZE)
        self.assertIn("attachment", response.headers["Content-Disposition"].lower())
        self.assertEqual(response.get_data(), b"")

    def test_range_request_streams_only_requested_bytes(self):
        response = self.client.get(
            "/download/file/large.mp4?inline=1",
            headers={"Range": "bytes=0-1023"},
        )

        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content_length, 1024)
        self.assertEqual(
            response.headers["Content-Range"],
            f"bytes 0-1023/{self.LARGE_FILE_SIZE}",
        )
        self.assertIn("inline", response.headers["Content-Disposition"].lower())
        self.assertEqual(len(response.get_data()), 1024)
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")

    def test_active_content_is_never_served_inline(self):
        path = os.path.join(self.temp_dir.name, "unsafe.html")
        with open(path, "w", encoding="utf-8") as file:
            file.write("<script>document.body.textContent = 'unsafe';</script>")

        response = self.client.get("/download/file/unsafe.html?inline=1")

        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"].lower())
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")


if __name__ == "__main__":
    unittest.main()
