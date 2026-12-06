"""Disk-backed asynchronous ZIP jobs shared by the download pages."""
from __future__ import annotations
import fcntl, json, logging, os, re, shutil, stat, threading, time, uuid, zipfile
from contextlib import contextmanager
from typing import Any
from app.services.checksums import file_sha256
from app.config import (BASE_DIR, ZIP_DEFLATED_EXTENSIONS, ZIP_DOWNLOAD_COMPRESSION_LEVEL,
    ZIP_DOWNLOAD_JOB_TTL_SECONDS, ZIP_DOWNLOAD_MAX_FILES, ZIP_DOWNLOAD_PROGRESS_INTERVAL,
    ZIP_DOWNLOAD_TEMP_DIR, ZIP_STORED_EXTENSIONS)

LOG = logging.getLogger(__name__)
_JOB_ID = re.compile(r"^[a-f0-9]{32}$")

class ZipJobError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message, self.status_code = message, status_code

class _Cancelled(Exception):
    pass

class ZipDownloadManager:
    """Create private ZIPs in background threads and expose pollable job state."""
    def __init__(self, root_dir: str, *, deflated_extensions: set[str] | frozenset[str],
                 stored_extensions: set[str] | frozenset[str], compression_level: int = 6,
                 ttl_seconds: int = 21600, max_files: int = 500,
                 progress_interval: int = 16 * 1024 * 1024,
                 copy_buffer_size: int = 1024 * 1024, cleanup_interval: int = 300,
                 start_cleanup_thread: bool = False):
        self.root_dir = os.path.abspath(root_dir)
        self.deflated = frozenset(self._extension(x) for x in deflated_extensions)
        self.stored = frozenset(self._extension(x) for x in stored_extensions)
        overlap = self.deflated & self.stored
        if overlap:
            raise ValueError(f"ZIP compression extension lists overlap: {sorted(overlap)}")
        self.level = max(0, min(9, int(compression_level)))
        self.ttl = max(60, int(ttl_seconds))
        self.max_files = max(1, int(max_files))
        self.progress_interval = max(1024 * 1024, int(progress_interval))
        self.copy_buffer_size = max(64 * 1024, int(copy_buffer_size))
        self.cleanup_interval = max(30, int(cleanup_interval))
        self._cleanup_lock, self._last_cleanup = threading.Lock(), 0.0
        os.makedirs(self.root_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.root_dir, 0o700)
        except OSError:
            LOG.warning("Could not enforce private permissions on ZIP job directory.")
        if start_cleanup_thread:
            threading.Thread(target=self._cleanup_loop, name="zip-job-cleanup", daemon=True).start()

    def _cleanup_loop(self):
        while True:
            time.sleep(self.cleanup_interval)
            try:
                self.cleanup_expired(force=True)
            except Exception:
                LOG.exception("Unexpected error in ZIP job cleanup loop.")

    @staticmethod
    def _extension(value):
        value = str(value).strip().lower()
        return value if value.startswith(".") else f".{value}" if value else ""

    def compression_for(self, filename):
        extension = os.path.splitext(filename)[1].lower()
        if extension in self.stored:
            return zipfile.ZIP_STORED
        if extension in self.deflated:
            return zipfile.ZIP_DEFLATED
        # Unknown extensions default to ZIP_STORED to avoid wasted CPU time.
        return zipfile.ZIP_STORED

    def _dir(self, job_id):
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ZipJobError("Ungültige ZIP-Download-ID.", 404)
        return os.path.join(self.root_dir, job_id)

    @staticmethod
    def _read(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write(path, data):
        temp = os.path.join(os.path.dirname(path), f".state-{uuid.uuid4().hex}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=True, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
            os.chmod(path, 0o600)
        except Exception:
            try: os.remove(temp)
            except OSError: pass
            raise

    def _status(self, job_id, state, done, total, count, message, sha256=None):
        payload = {
            "state": state, "processed_bytes": int(done), "total_bytes": int(total),
            "file_count": int(count), "message": message, "updated_at": time.time(),
        }
        if sha256 is not None:
            payload["sha256"] = sha256
        self._write(os.path.join(self._dir(job_id), "status.json"), payload)

    @contextmanager
    def _lock(self, job_id):
        directory = self._dir(job_id)
        if not os.path.isdir(directory):
            raise ZipJobError("Der ZIP-Download existiert nicht mehr.", 404)
        fd = os.open(os.path.join(directory, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield directory
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _pid_alive(pid):
        if not pid: return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError: return False
        except PermissionError: return True
        except OSError: return False

    @staticmethod
    def _worker_pid(directory):
        try:
            with open(os.path.join(directory, ".worker"), "r", encoding="ascii") as f:
                return int(f.read().strip())
        except (OSError, ValueError): return None

    @staticmethod
    def _source(source_root, filename: Any):
        if (not isinstance(filename, str) or not filename or filename.startswith(".")
            or filename in {".", ".."} or os.path.basename(filename) != filename
            or "/" in filename or "\\" in filename):
            raise ZipJobError("Ungültiger Dateiname in der Auswahl.", 400)
        path = os.path.join(source_root, filename)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            raise ZipJobError(f"Die ausgewählte Datei ist nicht mehr vorhanden: {filename}", 404)
        except PermissionError:
            raise ZipJobError(f"Keine Berechtigung für die Datei: {filename}", 403)
        if not stat.S_ISREG(info.st_mode):
            raise ZipJobError("Es können nur reguläre Dateien heruntergeladen werden.", 400)
        try:
            if os.path.commonpath((source_root, os.path.realpath(path))) != source_root:
                raise ZipJobError("Ungültiger Dateipfad in der Auswahl.", 400)
        except ValueError:
            raise ZipJobError("Ungültiger Dateipfad in der Auswahl.", 400)
        return path, info

    def create_job(self, source_dir, filenames: Any, namespace,
                   download_name="greenstone51_downloads.zip"):
        self.cleanup_expired()
        if not isinstance(filenames, list) or not filenames:
            raise ZipJobError("Bitte wähle mindestens eine Datei aus.", 400)
        if len(filenames) > self.max_files:
            raise ZipJobError(f"Es können höchstens {self.max_files} Dateien auf einmal gepackt werden.", 413)
        source_root = os.path.realpath(source_dir)
        if not os.path.isdir(source_root):
            raise ZipJobError("Der Download-Ordner ist nicht verfügbar.", 503)
        entries, seen, total = [], set(), 0
        for filename in filenames:
            path, info = self._source(source_root, filename)
            if filename in seen: continue
            seen.add(filename)
            entries.append({"filename": filename, "path": path, "size": info.st_size,
                "mtime_ns": info.st_mtime_ns, "compression": self.compression_for(filename)})
            total += info.st_size
        if not entries:
            raise ZipJobError("Bitte wähle mindestens eine gültige Datei aus.", 400)
        job_id = uuid.uuid4().hex
        directory = self._dir(job_id)
        os.mkdir(directory, 0o700)
        try:
            self._write(os.path.join(directory, "metadata.json"), {
                "namespace": namespace, "entries": entries, "total_bytes": total,
                "download_name": download_name,
            })
            self._status(job_id, "queued", 0, total, len(entries), "ZIP-Archiv wird vorbereitet.")
            self._start_worker(job_id)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return job_id

    def _start_worker(self, job_id):
        with self._lock(job_id) as directory:
            current = self._read(os.path.join(directory, "status.json")) or {}
            if current.get("state") not in {"queued", "processing", "cancelling"}: return False
            marker = os.path.join(directory, ".worker")
            if self._pid_alive(self._worker_pid(directory)): return False
            try: os.remove(marker)
            except FileNotFoundError: pass
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(str(os.getpid()))
                f.flush()
                os.fsync(f.fileno())
        thread = threading.Thread(target=self._run, args=(job_id,),
                                  name=f"zip-{job_id[:8]}", daemon=True)
        try:
            thread.start()
            return True
        except Exception:
            try: os.remove(os.path.join(self._dir(job_id), ".worker"))
            except OSError: pass
            raise

    @staticmethod
    def _cancel_requested(directory):
        return os.path.exists(os.path.join(directory, ".cancel"))

    def _run(self, job_id):
        directory = self._dir(job_id)
        temporary, final = (os.path.join(directory, "archive.building"),
                            os.path.join(directory, "archive.zip"))
        try:
            metadata = self._read(os.path.join(directory, "metadata.json"))
            if metadata is None: raise RuntimeError("ZIP job metadata missing")
            entries = metadata["entries"]
            total = int(metadata["total_bytes"])
            count = len(entries)
            processed, next_update = 0, self.progress_interval
            if self._cancel_requested(directory): raise _Cancelled()
            self._status(job_id, "processing", 0, total, count, "ZIP-Archiv wird gepackt.")
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=self.level, allowZip64=True) as archive:
                for index, entry in enumerate(entries, 1):
                    if self._cancel_requested(directory): raise _Cancelled()
                    fd = os.open(entry["path"], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                    with os.fdopen(fd, "rb") as source:
                        before = os.fstat(source.fileno())
                        if (not stat.S_ISREG(before.st_mode) or before.st_size != entry["size"]
                            or before.st_mtime_ns != entry["mtime_ns"]):
                            raise RuntimeError(f"Quelldatei wurde verändert: {entry['filename']}")
                        member = zipfile.ZipInfo(entry["filename"])
                        member.compress_type = int(entry["compression"])
                        member.external_attr = (stat.S_IFREG | 0o644) << 16
                        member.create_system = 3
                        copied = 0
                        with archive.open(member, "w", force_zip64=True) as target:
                            while True:
                                if self._cancel_requested(directory): raise _Cancelled()
                                block = source.read(self.copy_buffer_size)
                                if not block: break
                                target.write(block)
                                copied += len(block)
                                processed += len(block)
                                if processed >= next_update or processed >= total:
                                    self._status(job_id, "processing", processed, total, count,
                                        f"ZIP-Archiv wird gepackt ({index}/{count} Dateien).")
                                    while next_update <= processed: next_update += self.progress_interval
                        after = os.fstat(source.fileno())
                        if (copied != entry["size"] or after.st_size != entry["size"]
                            or after.st_mtime_ns != entry["mtime_ns"]):
                            raise RuntimeError(f"Quelldatei wurde während des Packens verändert: {entry['filename']}")
                    self._status(job_id, "processing", processed, total, count,
                                 f"ZIP-Archiv wird gepackt ({index}/{count} Dateien).")
            with open(temporary, "rb") as f:
                os.fsync(f.fileno())
            os.chmod(temporary, 0o600)

            # Hash only after ZipFile has written and closed the central directory.
            archive_sha256 = file_sha256(temporary, use_cache=False)
            with self._lock(job_id) as locked:
                if self._cancel_requested(locked):
                    raise _Cancelled()
                os.replace(temporary, final)
                self._status(job_id, "completed", total, total, count,
                             "ZIP-Archiv ist fertig. Der Download startet.",
                             sha256=archive_sha256)
            LOG.info("ZIP job %s completed: %d files, %d bytes", job_id, count, total)
        except _Cancelled:
            for path in (temporary, final):
                try: os.remove(path)
                except OSError: pass
            metadata = self._read(os.path.join(directory, "metadata.json")) or {}
            try:
                self._status(job_id, "cancelled", 0, int(metadata.get("total_bytes", 0)),
                             len(metadata.get("entries", [])), "ZIP-Erstellung wurde abgebrochen.")
            except OSError: LOG.exception("Could not persist cancellation for ZIP job %s", job_id)
        except Exception:
            LOG.exception("ZIP job %s failed", job_id)
            for path in (temporary, final):
                try: os.remove(path)
                except OSError: pass
            metadata = self._read(os.path.join(directory, "metadata.json")) or {}
            try:
                self._status(job_id, "failed", 0, int(metadata.get("total_bytes", 0)),
                    len(metadata.get("entries", [])),
                    "ZIP-Erstellung fehlgeschlagen. Prüfe, ob die Dateien noch vorhanden und lesbar sind.")
            except OSError: LOG.exception("Could not persist failure for ZIP job %s", job_id)
        finally:
            try: os.remove(os.path.join(directory, ".worker"))
            except OSError: pass

    def _load(self, job_id, namespace):
        directory = self._dir(job_id)
        metadata, status = (self._read(os.path.join(directory, "metadata.json")),
                            self._read(os.path.join(directory, "status.json")))
        if metadata is None or status is None or metadata.get("namespace") != namespace:
            raise ZipJobError("Der ZIP-Download existiert nicht mehr oder du hast keinen Zugriff.", 404)
        return directory, metadata, status

    def get_status(self, job_id, namespace):
        directory, metadata, status = self._load(job_id, namespace)
        if status.get("state") in {"queued", "processing", "cancelling"}:
            self._start_worker(job_id)
            status = self._read(os.path.join(directory, "status.json")) or status
        checksum = status.get("sha256")
        if status.get("state") == "completed" and (
            not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum)
        ):
            # Upgrade completed jobs created before SHA-256 support.
            archive_path = os.path.join(directory, "archive.zip")
            try:
                if os.path.isfile(archive_path):
                    checksum = file_sha256(archive_path, use_cache=False)
                    self._status(job_id, "completed", int(status.get("total_bytes", 0)),
                        int(status.get("total_bytes", 0)),
                        int(status.get("file_count", len(metadata["entries"]))),
                        status.get("message", "ZIP-Archiv ist fertig."), sha256=checksum)
            except OSError:
                checksum = None
        total, processed = int(status.get("total_bytes", 0)), int(status.get("processed_bytes", 0))
        percent = 100 if status.get("state") == "completed" else min(100, int(processed * 100 / total)) if total else 0
        return {"success": True, "state": status.get("state", "unknown"),
            "processed_bytes": processed, "total_bytes": total,
            "file_count": int(status.get("file_count", len(metadata["entries"]))),
            "message": status.get("message", ""), "progress_percent": percent,
            "sha256": checksum if status.get("state") == "completed" else None}

    def get_archive(self, job_id, namespace):
        directory, metadata, status = self._load(job_id, namespace)
        if status.get("state") != "completed":
            raise ZipJobError("Das ZIP-Archiv ist noch nicht fertig.", 409)
        lease_fd = -1
        try:
            lease_fd = os.open(os.path.join(directory, ".download.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(lease_fd, fcntl.LOCK_SH)
            directory, metadata, status = self._load(job_id, namespace)
            archive = os.path.join(directory, "archive.zip")
            if status.get("state") != "completed" or not os.path.isfile(archive):
                raise ZipJobError("Das ZIP-Archiv wurde bereits entfernt.", 404)
            checksum = status.get("sha256")
            if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
                checksum = file_sha256(archive, use_cache=False)
            self._status(job_id, "completed", int(status.get("total_bytes", 0)),
                int(status.get("total_bytes", 0)), int(status.get("file_count", 0)),
                "ZIP-Archiv wird heruntergeladen.", sha256=checksum)
            return archive, metadata.get("download_name", "greenstone51_downloads.zip"), lease_fd, checksum
        except Exception:
            if lease_fd >= 0:
                try: fcntl.flock(lease_fd, fcntl.LOCK_UN)
                finally: os.close(lease_fd)
            raise

    def release_download(self, job_id, lease_fd):
        try: fcntl.flock(lease_fd, fcntl.LOCK_UN)
        except OSError: pass
        try: os.close(lease_fd)
        except OSError: pass
        self.delete_job(job_id)

    def cancel_job(self, job_id, namespace):
        with self._lock(job_id) as directory:
            metadata, status = (self._read(os.path.join(directory, "metadata.json")),
                                self._read(os.path.join(directory, "status.json")))
            if metadata is None or status is None or metadata.get("namespace") != namespace:
                raise ZipJobError("Der ZIP-Download existiert nicht mehr.", 404)
            state = status.get("state")
            if state == "completed":
                raise ZipJobError("Das ZIP-Archiv ist bereits fertig; der Download kann gestartet werden.", 409)
            if state in {"queued", "processing", "cancelling"}:
                fd = os.open(os.path.join(directory, ".cancel"), os.O_WRONLY | os.O_CREAT, 0o600)
                os.close(fd)
                self._status(job_id, "cancelling", int(status.get("processed_bytes", 0)),
                    int(status.get("total_bytes", 0)), int(status.get("file_count", 0)),
                    "ZIP-Erstellung wird abgebrochen …")
            elif state not in {"cancelled", "failed"}:
                raise ZipJobError("Dieser ZIP-Download kann nicht abgebrochen werden.", 409)
        if state in {"queued", "processing", "cancelling"}:
            self._start_worker(job_id)
            state = "cancelling"
        return {"success": True, "state": state}

    def delete_job(self, job_id):
        try: shutil.rmtree(self._dir(job_id), ignore_errors=True)
        except ZipJobError: pass

    def cleanup_expired(self, *, force=False):
        mono = time.monotonic()
        with self._cleanup_lock:
            if not force and mono - self._last_cleanup < self.cleanup_interval: return 0
            self._last_cleanup = mono
        try: ids = os.listdir(self.root_dir)
        except OSError: return 0
        removed, now = 0, time.time()
        for job_id in ids:
            if not _JOB_ID.fullmatch(job_id): continue
            try:
                with self._lock(job_id) as directory:
                    status = self._read(os.path.join(directory, "status.json")) or {}
                    updated = float(status.get("updated_at", os.path.getmtime(directory)))
                    if now - updated < self.ttl or self._pid_alive(self._worker_pid(directory)): continue
                    lease_fd = os.open(os.path.join(directory, ".download.lock"), os.O_RDWR | os.O_CREAT, 0o600)
                    try:
                        try: fcntl.flock(lease_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError: continue
                        shutil.rmtree(directory, ignore_errors=True)
                        removed += 1
                    finally:
                        fcntl.flock(lease_fd, fcntl.LOCK_UN)
                        os.close(lease_fd)
            except (FileNotFoundError, ZipJobError, OSError, ValueError):
                continue
        if removed: LOG.info("Removed %d expired ZIP job(s)", removed)
        return removed

download_zip_manager = ZipDownloadManager(
    ZIP_DOWNLOAD_TEMP_DIR or os.path.join(BASE_DIR, ".download_jobs"),
    deflated_extensions=ZIP_DEFLATED_EXTENSIONS,
    stored_extensions=ZIP_STORED_EXTENSIONS,
    compression_level=ZIP_DOWNLOAD_COMPRESSION_LEVEL,
    ttl_seconds=ZIP_DOWNLOAD_JOB_TTL_SECONDS,
    max_files=ZIP_DOWNLOAD_MAX_FILES,
    progress_interval=ZIP_DOWNLOAD_PROGRESS_INTERVAL,
    start_cleanup_thread=True,
)
