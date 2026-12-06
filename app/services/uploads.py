import fcntl
import stat
import json
import os
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta

from flask import session
from werkzeug.utils import secure_filename

from app.config import BASE_DIR
from app.services.checksums import get_or_schedule_file_sha256

# ================= PATHS & SETTINGS =================
UPLOAD_FOLDER = os.path.abspath(os.path.join(BASE_DIR, 'uploads'))
DOWNLOAD_FOLDER = UPLOAD_FOLDER
# Temporary folder for the Multimedia area.
MM_UPLOAD_DIR = os.path.abspath(os.path.join(BASE_DIR, 'mm_uploads'))

# Upload cleanup settings (read from .env / process environment).
UPLOAD_AGE_CLEANUP_ENABLED = os.getenv("UPLOAD_AGE_CLEANUP_ENABLED", "true").strip().lower() in {
    "1", "true", "yes", "on"
}
UPLOAD_RETENTION_DAYS = int(os.getenv("UPLOAD_RETENTION_DAYS", "14"))
if UPLOAD_RETENTION_DAYS < 1:
    raise ValueError("UPLOAD_RETENTION_DAYS must be at least 1")

UPLOAD_CLEANUP_TIME = os.getenv("UPLOAD_CLEANUP_TIME", "00:00").strip()
try:
    UPLOAD_CLEANUP_SCHEDULE_TIME = datetime.strptime(
        UPLOAD_CLEANUP_TIME, "%H:%M"
    ).time()
except ValueError as e:
    raise ValueError(
        "UPLOAD_CLEANUP_TIME must use 24-hour HH:MM format (for example 00:00)"
    ) from e

CLEANUP_STATE_FILE = os.path.abspath(os.path.join(BASE_DIR, ".cleanup_state.json"))
CLEANUP_LOCK_FILE = os.path.abspath(os.path.join(BASE_DIR, ".cleanup.lock"))
PROTECTED_FILES_LIST = os.path.abspath(os.path.join(UPLOAD_FOLDER, '.protected_files.json'))


def ensure_upload_dirs():
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    os.makedirs(MM_UPLOAD_DIR, exist_ok=True)


# ================= RATE LIMITING =================
upload_attempts = defaultdict(list)
RATE_LIMIT_WINDOW = 60
RATE_LIMIT_MAX_REQUESTS = 10


def get_upload_client_id():
    if 'upload_client_id' not in session:
        session['upload_client_id'] = uuid.uuid4().hex
    return session['upload_client_id']


def is_rate_limited(client_id):
    now = time.time()
    upload_attempts[client_id] = [t for t in upload_attempts[client_id] if now - t < RATE_LIMIT_WINDOW]
    if len(upload_attempts[client_id]) >= RATE_LIMIT_MAX_REQUESTS:
        return True
    upload_attempts[client_id].append(now)
    return False


# ================= FILE HANDLING =================
def get_request_files(request_files):
    """Collect all non-empty uploaded files from request.files."""
    raw_files = []
    for key in request_files:
        raw_files.extend(request_files.getlist(key))
    return [f for f in raw_files if f and f.filename != '']


def save_uploaded_files(files, target_folder, custom_name_raw=''):
    """Save uploaded files into target_folder. Returns (count, saved_filenames)."""
    count = 0
    uploaded_names = []
    total_files = len(files)

    for idx, file in enumerate(files):
        orig_filename = secure_filename(file.filename)
        if not orig_filename:
            orig_filename = f"upload_{uuid.uuid4().hex[:8]}"

        _, ext = os.path.splitext(orig_filename)

        if custom_name_raw:
            clean_custom = secure_filename(custom_name_raw)
            if not clean_custom:
                clean_custom = f"upload_{uuid.uuid4().hex[:8]}"

            custom_base, custom_ext = os.path.splitext(clean_custom)
            if not custom_ext and ext:
                file_ext = ext
                base_name = clean_custom
            else:
                file_ext = custom_ext
                base_name = custom_base

            if total_files > 1:
                filename = f"{base_name}_{idx + 1}{file_ext}"
            else:
                filename = f"{base_name}{file_ext}"
        else:
            filename = orig_filename

        save_path = os.path.join(target_folder, filename)
        file.save(save_path)
        os.utime(save_path, None)
        count += 1
        uploaded_names.append(filename)

    return count, uploaded_names


def list_visible_files(folder):
    """Return file metadata and queue SHA-256 calculation without blocking requests."""
    file_list = []
    if not os.path.isdir(folder):
        return file_list
    try:
        filenames = os.listdir(folder)
    except OSError:
        return file_list

    for filename in filenames:
        if filename.startswith('.'):
            continue
        path = os.path.join(folder, filename)
        try:
            before = os.lstat(path)
            if not stat.S_ISREG(before.st_mode):
                continue
            checksum, checksum_state = get_or_schedule_file_sha256(path)
            after = os.stat(path, follow_symlinks=False)
            if (
                before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                checksum, checksum_state = None, "pending"
            file_list.append({
                "name": filename,
                "size": before.st_size,
                "mtime": before.st_mtime,
                "sha256": checksum,
                "sha256_status": checksum_state,
            })
        except OSError:
            continue
    return file_list


# ================= CLEANUP =================
def cleanup_uploads_folder():
    folder = UPLOAD_FOLDER
    if not os.path.exists(folder):
        return
    files = [
        os.path.join(folder, f) for f in os.listdir(folder)
        if os.path.isfile(os.path.join(folder, f))
    ]
    if len(files) > 50:
        files.sort(key=os.path.getmtime)
        files_to_delete = files[:len(files) - 50]
        for fpath in files_to_delete:
            fname = os.path.basename(fpath)
            if not is_file_protected(fname, fpath):
                try:
                    os.remove(fpath)
                except OSError:
                    pass


def is_file_protected(filename, filepath):
    if filename.startswith('.'):
        return True

    if os.path.exists(PROTECTED_FILES_LIST):
        try:
            with open(PROTECTED_FILES_LIST, 'r', encoding='utf-8') as f:
                protected_files = json.load(f)
            if not isinstance(protected_files, list):
                raise ValueError("Protected-files list must contain a JSON array")
            return filename in protected_files
        except Exception as e:
            # Fail closed: a broken protection list must never cause protected
            # uploads to be deleted.
            print(
                f"[Upload Cleanup] Cannot read protected-files list; "
                f"preserving '{filename}': {e}",
                flush=True
            )
            return True

    return False


def cleanup_expired_uploads():
    """Delete unprotected regular files older than the configured retention."""
    folder = UPLOAD_FOLDER
    if not os.path.isdir(folder):
        return True

    cutoff_timestamp = time.time() - (UPLOAD_RETENTION_DAYS * 24 * 60 * 60)
    deleted_count = 0
    failed_count = 0
    scan_failed = False

    def log_walk_error(error):
        nonlocal scan_failed
        scan_failed = True
        print(f"[Upload Cleanup] Cannot scan directory: {error}", flush=True)

    # Scan recursively, but leave hidden directories and their contents alone.
    for root, dirnames, filenames in os.walk(
        folder, topdown=True, onerror=log_walk_error, followlinks=False
    ):
        dirnames[:] = [
            dirname for dirname in dirnames if not dirname.startswith('.')
        ]

        for filename in filenames:
            filepath = os.path.join(root, filename)

            if is_file_protected(filename, filepath):
                continue

            try:
                # Never follow symlinks or delete their targets.
                if os.path.islink(filepath) or not os.path.isfile(filepath):
                    continue

                if os.path.getmtime(filepath) < cutoff_timestamp:
                    os.remove(filepath)
                    deleted_count += 1
            except FileNotFoundError:
                # Another worker may have removed the same file.
                continue
            except OSError as e:
                failed_count += 1
                print(
                    f"[Upload Cleanup] Could not delete '{filepath}': {e}",
                    flush=True
                )

    print(
        f"[Upload Cleanup] Deleted {deleted_count} expired file(s); "
        f"{failed_count} deletion failure(s).",
        flush=True
    )
    return not scan_failed and failed_count == 0


def _read_last_cleanup_date():
    if not os.path.exists(CLEANUP_STATE_FILE):
        return None

    try:
        with open(CLEANUP_STATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data.get('last_cleanup_date')
    except Exception as e:
        print(
            f"[Upload Cleanup] Could not read cleanup state; "
            f"will perform a catch-up run: {e}",
            flush=True
        )
        return None


def _write_cleanup_date(cleanup_date):
    # Atomic replacement prevents a partial state file if the process stops
    # while writing. The lock below serializes all application workers.
    temp_path = f"{CLEANUP_STATE_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp_path, 'w', encoding='utf-8') as f:
            json.dump({'last_cleanup_date': cleanup_date}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, CLEANUP_STATE_FILE)
    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass


def run_scheduled_cleanup(now=None):
    """Run at most once per local calendar day, including after missed runs."""
    if not UPLOAD_AGE_CLEANUP_ENABLED:
        return True

    now = now or datetime.now()
    today_str = now.strftime('%Y-%m-%d')
    scheduled_time = datetime.combine(now.date(), UPLOAD_CLEANUP_SCHEDULE_TIME)
    if now < scheduled_time:
        return True

    # Gunicorn/uWSGI or Flask's reloader can start this more than once.
    # An OS-level lock ensures only one process performs a given day's cleanup.
    with open(CLEANUP_LOCK_FILE, 'a', encoding='utf-8') as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        if _read_last_cleanup_date() == today_str:
            return True

        print(
            f"[Upload Cleanup] Starting scheduled cleanup at "
            f"{now.strftime('%Y-%m-%d %H:%M:%S')} "
            f"(retention: {UPLOAD_RETENTION_DAYS} days).",
            flush=True
        )

        if not cleanup_expired_uploads():
            print(
                "[Upload Cleanup] Cleanup was incomplete; it will be retried.",
                flush=True
            )
            return False

        try:
            _write_cleanup_date(today_str)
        except OSError as e:
            print(
                f"[Upload Cleanup] Could not save cleanup state; "
                f"the cleanup may run again: {e}",
                flush=True
            )
            return False

    return True


def start_scheduled_cleanup():
    if not UPLOAD_AGE_CLEANUP_ENABLED:
        print(
            "[Upload Cleanup] Disabled via UPLOAD_AGE_CLEANUP_ENABLED.",
            flush=True
        )
        return

    def loop():
        while True:
            try:
                now = datetime.now()
                today_str = now.strftime('%Y-%m-%d')
                last_cleanup = _read_last_cleanup_date()
                scheduled_time = datetime.combine(
                    now.date(), UPLOAD_CLEANUP_SCHEDULE_TIME
                )

                if last_cleanup == today_str:
                    # Today's run is complete; sleep until tomorrow's schedule.
                    next_run = scheduled_time + timedelta(days=1)
                elif now >= scheduled_time:
                    # Also catches up if the service was down at the scheduled
                    # time. The state file prevents duplicate daily runs.
                    if not run_scheduled_cleanup(now):
                        time.sleep(15 * 60)
                        continue
                    next_run = scheduled_time + timedelta(days=1)
                else:
                    next_run = scheduled_time

                time.sleep(max(1, (next_run - datetime.now()).total_seconds()))
            except Exception as e:
                print(f"[Upload Cleanup] Scheduler error: {e}", flush=True)
                time.sleep(60)

    thread = threading.Thread(
        target=loop,
        name="upload-expiration-cleanup",
        daemon=True
    )
    thread.start()
