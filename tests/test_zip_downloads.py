"""Unit tests for the disk-backed ZIP job manager."""
import hashlib, json, os, tempfile, time, unittest, zipfile
os.environ.setdefault("FLASK_SECRET_KEY", "unit-test-key-" * 8)
from app.services.zip_downloads import ZipDownloadManager, ZipJobError

class ZipDownloadManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.source = os.path.join(self.temp.name, "source")
        self.jobs = os.path.join(self.temp.name, "jobs")
        os.mkdir(self.source)
        self.manager = ZipDownloadManager(
            self.jobs, deflated_extensions={".txt", ".log"},
            stored_extensions={".png", ".mp4", ".zip"},
            ttl_seconds=3600, progress_interval=1024 * 1024,
            copy_buffer_size=64 * 1024,
        )

    def tearDown(self):
        self.temp.cleanup()

    def wait_for_state(self, job_id, expected, namespace="public", timeout=10):
        deadline, last = time.time() + timeout, None
        while time.time() < deadline:
            last = self.manager.get_status(job_id, namespace)
            if last["state"] == expected:
                return last
            if last["state"] == "failed":
                self.fail(last["message"])
            time.sleep(0.02)
        self.fail(f"timed out waiting for {expected}: {last}")

    def test_per_extension_compression_and_valid_archive(self):
        with open(os.path.join(self.source, "notes.txt"), "wb") as f:
            f.write(b"hello world\n" * 20000)
        with open(os.path.join(self.source, "data.png"), "wb") as f:
            f.write(os.urandom(4096))
        with open(os.path.join(self.source, "unknown.blob"), "wb") as f:
            f.write(os.urandom(2048))
        job = self.manager.create_job(self.source, ["notes.txt", "data.png", "unknown.blob"], "public")
        self.assertEqual(self.wait_for_state(job, "completed")["progress_percent"], 100)
        path, _, lease, checksum = self.manager.get_archive(job, "public")
        with open(path, "rb") as archive_file:
            self.assertEqual(checksum, hashlib.sha256(archive_file.read()).hexdigest())
        self.assertEqual(self.manager.get_status(job, "public")["sha256"], checksum)
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            methods = {item.filename: item.compress_type for item in archive.infolist()}
            self.assertEqual(methods["notes.txt"], zipfile.ZIP_DEFLATED)
            self.assertEqual(methods["data.png"], zipfile.ZIP_STORED)
            self.assertEqual(methods["unknown.blob"], zipfile.ZIP_STORED)
            self.assertEqual(archive.read("notes.txt"), b"hello world\n" * 20000)
        self.manager.release_download(job, lease)
        self.assertFalse(os.path.exists(os.path.join(self.jobs, job)))

    def test_missing_and_traversal_are_rejected(self):
        with self.assertRaises(ZipJobError):
            self.manager.create_job(self.source, ["missing.txt"], "public")
        for filename in ("../secret.txt", "..\\secret.txt"):
            with self.assertRaises(ZipJobError):
                self.manager.create_job(self.source, [filename], "public")

    def test_namespaces_are_isolated(self):
        with open(os.path.join(self.source, "one.txt"), "w") as f:
            f.write("one")
        job = self.manager.create_job(self.source, ["one.txt"], "mmag")
        with self.assertRaises(ZipJobError):
            self.manager.get_status(job, "public")
        self.wait_for_state(job, "completed", namespace="mmag")

    def test_cancel_cleans_temporary_archive(self):
        with open(os.path.join(self.source, "large.txt"), "wb") as f:
            f.write(os.urandom(16 * 1024 * 1024))
        job = self.manager.create_job(self.source, ["large.txt"], "public")
        self.manager.cancel_job(job, "public")
        deadline = time.time() + 10
        while time.time() < deadline:
            state = self.manager.get_status(job, "public")["state"]
            if state == "cancelled":
                directory = os.path.join(self.jobs, job)
                self.assertFalse(os.path.exists(os.path.join(directory, "archive.zip")))
                self.assertFalse(os.path.exists(os.path.join(directory, "archive.building")))
                return
            time.sleep(0.02)
        self.fail("cancellation did not finish")

    def test_cleanup_respects_active_download_lease(self):
        with open(os.path.join(self.source, "old.txt"), "w") as f:
            f.write("old")
        job = self.manager.create_job(self.source, ["old.txt"], "public")
        self.wait_for_state(job, "completed")
        path, _, lease, checksum = self.manager.get_archive(job, "public")
        status_path = os.path.join(self.jobs, job, "status.json")
        with open(status_path, encoding="utf-8") as f:
            status = json.load(f)
        status["updated_at"] = 0
        with open(status_path, "w", encoding="utf-8") as f:
            json.dump(status, f)
        self.manager.cleanup_expired(force=True)
        self.assertTrue(os.path.isfile(path))
        self.manager.release_download(job, lease)
        self.assertFalse(os.path.exists(os.path.join(self.jobs, job)))

    def test_expired_idle_job_is_removed(self):
        with open(os.path.join(self.source, "old.txt"), "w") as f:
            f.write("expired")
        job = self.manager.create_job(self.source, ["old.txt"], "public")
        self.wait_for_state(job, "completed")
        status_path = os.path.join(self.jobs, job, "status.json")
        with open(status_path, encoding="utf-8") as f:
            status = json.load(f)
        status["updated_at"] = 0
        with open(status_path, "w", encoding="utf-8") as f:
            json.dump(status, f)
        self.manager.cleanup_expired(force=True)
        self.assertFalse(os.path.exists(os.path.join(self.jobs, job)))

if __name__ == "__main__":
    unittest.main()
