"""Regression tests for all direct file download routes."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("FLASK_SECRET_KEY", "unit-test-key-" * 8)
os.environ["UPLOAD_AGE_CLEANUP_ENABLED"] = "false"

from app.routes import mmag as mmag_module
from app import create_app
from app.routes import upload as upload_routes

# Use an isolated in-memory database; tests must not modify the server database.
app = create_app({
    "TESTING": True,
    "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
})


class LargeFileDownloadTests(unittest.TestCase):
    LARGE_FILE_SIZE = 19 * 1024 ** 3
    TEST_CHECKSUM = "0" * 64

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_download_folder = app.config["DOWNLOAD_FOLDER"]
        self.previous_mm_upload_dir = upload_routes.MM_UPLOAD_DIR
        self.previous_mmag_download_folder = mmag_module.MMAG_DOWNLOAD_FOLDER

        app.config["DOWNLOAD_FOLDER"] = self.temp_dir.name
        upload_routes.MM_UPLOAD_DIR = self.temp_dir.name
        mmag_module.MMAG_DOWNLOAD_FOLDER = self.temp_dir.name
        self.client = app.test_client()

        # The purpose of this regression test is range/streaming behavior, not
        # hashing 19 GiB on every HEAD and GET request. Real digest calculation
        # is covered separately by tests/test_checksum_utils.py.
        checksum_patch = mock.patch(
            "app.services.downloads.file_sha256_stream",
            return_value=self.TEST_CHECKSUM,
        )
        checksum_patch.start()
        self.addCleanup(checksum_patch.stop)

        self.large_file = os.path.join(self.temp_dir.name, "large.mp4")
        try:
            with open(self.large_file, "wb") as file:
                file.truncate(self.LARGE_FILE_SIZE)
        except OSError as error:
            self.temp_dir.cleanup()
            self.skipTest(f"Sparse 19 GiB test file is not supported: {error}")

        with self.client.session_transaction() as session:
            session["mm_logged_in"] = True
            session["mmag_authenticated"] = True

    def tearDown(self):
        app.config["DOWNLOAD_FOLDER"] = self.previous_download_folder
        upload_routes.MM_UPLOAD_DIR = self.previous_mm_upload_dir
        mmag_module.MMAG_DOWNLOAD_FOLDER = self.previous_mmag_download_folder
        self.temp_dir.cleanup()

    def test_all_three_file_routes_support_head_and_ranges(self):
        routes = (
            "/download/file/large.mp4?inline=1",
            "/multimedia-download/file/large.mp4?inline=1",
            "/mmag-download/file/large.mp4?inline=1",
        )
        for route in routes:
            with self.subTest(route=route):
                head = self.client.head(route)
                self.assertEqual(head.status_code, 200)
                self.assertEqual(head.content_length, self.LARGE_FILE_SIZE)
                self.assertEqual(head.get_data(), b"")
                self.assertEqual(head.headers["X-Checksum-SHA256"], self.TEST_CHECKSUM)

                response = self.client.get(route, headers={"Range": "bytes=0-1023"})
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response.content_length, 1024)
                self.assertEqual(
                    response.headers["Content-Range"],
                    f"bytes 0-1023/{self.LARGE_FILE_SIZE}",
                )
                self.assertEqual(len(response.get_data()), 1024)
                self.assertEqual(response.headers["Accept-Ranges"], "bytes")
                self.assertEqual(response.headers["X-Checksum-SHA256"], self.TEST_CHECKSUM)

    def test_active_content_is_never_served_inline(self):
        path = os.path.join(self.temp_dir.name, "unsafe.html")
        with open(path, "w", encoding="utf-8") as file:
            file.write("<script>document.body.textContent = 'unsafe';</script>")

        for route in (
            "/download/file/unsafe.html?inline=1",
            "/multimedia-download/file/unsafe.html?inline=1",
            "/mmag-download/file/unsafe.html?inline=1",
        ):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertIn("attachment", response.headers["Content-Disposition"].lower())
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")


if __name__ == "__main__":
    unittest.main()
