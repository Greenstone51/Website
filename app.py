import os
import logging
import io
import time
import uuid
import base64
import json
import threading
import subprocess
import requests
import psutil
import mimetypes
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from collections import defaultdict
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, send_from_directory, send_file, abort
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from config import *
from mmag import mmag_bp
from zip_downloads import ZipJobError, download_zip_manager

app = Flask(__name__)
# Keep application INFO messages visible in systemd/journald in production.
app.logger.setLevel(logging.INFO)

app.secret_key = FLASK_SECRET_KEY

# Temporary, isolated MMAG upload feature (remove this registration to disable it).
app.register_blueprint(mmag_bp)

# Latest public upload from the channel handle. The public Atom feed does not
# require a YouTube Data API key. The feed endpoint (/feeds/) is distinct from
# the WebSub notification topic path (/xml/feeds/).
YOUTUBE_CHANNEL_URL = (
    os.getenv("YOUTUBE_CHANNEL_URL", "").strip().rstrip("/")
    or "https://www.youtube.com/@greenst0ne51"
)
YOUTUBE_FEED_URL = "https://www.youtube.com/feeds/videos.xml"
YOUTUBE_CACHE_TTL = 900
_YOUTUBE_CACHE = {"expires": 0.0, "video": None}
_YOUTUBE_CACHE_LOCK = threading.Lock()


def _is_youtube_consent_response(response):
    """Detect Google's consent interstitial even when it returns HTTP 200."""
    final_url = (getattr(response, "url", "") or "").lower()
    body = (getattr(response, "text", "") or "")[:30000].lower()
    return (
        "consent.youtube.com" in final_url
        or "before you continue to youtube" in body
        or "consent.youtube.com/m" in body
    )


def _extract_youtube_channel_id(page_html):
    """Extract the stable UC channel ID from YouTube's public channel HTML."""
    patterns = (
        r'feeds/videos\.xml\?channel_id=(UC[A-Za-z0-9_-]{22})',
        r'["\'](?:channelId|externalId|externalChannelId|browseId|channel_id)["\']\s*:\s*["\'](UC[A-Za-z0-9_-]{22})["\']',
        r'/channel/(UC[A-Za-z0-9_-]{22})',
        r'data-channel-external-id=["\'](UC[A-Za-z0-9_-]{22})["\']',
        r'<meta\b(?=[^>]*\bitemprop=["\']channelId["\'])(?=[^>]*\bcontent=["\'](UC[A-Za-z0-9_-]{22})["\'])[^>]*>'
    )
    for pattern in patterns:
        match = re.search(pattern, page_html, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _video_from_youtube_renderer(renderer):
    """Normalize the common video renderers used in YouTube channel pages."""
    video_id = renderer.get("videoId", "")
    if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None

    title_data = renderer.get("title") or renderer.get("headline") or {}
    title = ""
    if isinstance(title_data, dict):
        title = title_data.get("simpleText", "")
        if not title:
            runs = title_data.get("runs", [])
            if isinstance(runs, list):
                title = "".join(
                    item.get("text", "") for item in runs if isinstance(item, dict)
                )

    published_data = renderer.get("publishedTimeText") or renderer.get("publishedTime") or {}
    published = (
        published_data.get("simpleText", "")
        if isinstance(published_data, dict)
        else ""
    )
    return {
        "id": video_id,
        "title": title or "Neuestes Video",
        "published": published,
        "url": f"https://www.youtube.com/watch?v={video_id}"
    }


def _extract_latest_video_from_youtube_page(page_html):
    """Read the first upload from YouTube's server-rendered videos tab."""
    marker_patterns = (
        r"(?:var\s+)?ytInitialData\s*=\s*",
        r'window\["ytInitialData"\]\s*=\s*',
        r"window\['ytInitialData'\]\s*=\s*",
        r'["\']ytInitialData["\']\s*:\s*'
    )
    decoder = json.JSONDecoder()
    initial_data = None

    for pattern in marker_patterns:
        for marker in re.finditer(pattern, page_html):
            try:
                initial_data, _ = decoder.raw_decode(page_html[marker.end():])
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(initial_data, (dict, list)):
                break
            initial_data = None
        if initial_data is not None:
            break

    if initial_data is None:
        return None

    # Iterative depth-first traversal avoids recursion-depth failures on large pages.
    pending = [initial_data]
    renderer_keys = (
        "videoRenderer",
        "gridVideoRenderer",
        "compactVideoRenderer",
        "reelItemRenderer"
    )
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key in renderer_keys:
                renderer = value.get(key)
                if isinstance(renderer, dict):
                    video = _video_from_youtube_renderer(renderer)
                    if video:
                        return video
            pending.extend(reversed(list(value.values())))
        elif isinstance(value, list):
            pending.extend(reversed(value))
    return None


def _extract_latest_video_from_youtube_feed(feed_content):
    """Parse the newest entry in YouTube's public Atom feed."""
    root = ET.fromstring(feed_content)
    entry = next(
        (node for node in list(root) if node.tag.rsplit("}", 1)[-1] == "entry"),
        None
    )
    if entry is None:
        return None

    def child_text(local_name):
        for child in list(entry):
            if child.tag.rsplit("}", 1)[-1] == local_name:
                return (child.text or "").strip()
        return ""

    video_id = child_text("videoId")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        entry_id = child_text("id")
        match = re.search(r"video:([A-Za-z0-9_-]{11})", entry_id)
        if not match:
            for child in list(entry):
                if child.tag.rsplit("}", 1)[-1] == "link":
                    match = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", child.attrib.get("href", ""))
                    if match:
                        break
        video_id = match.group(1) if match else ""

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None

    return {
        "id": video_id,
        "title": child_text("title") or "Neuestes Video",
        "published": child_text("published") or child_text("updated"),
        "url": f"https://www.youtube.com/watch?v={video_id}"
    }


def _youtube_data_api_get(resource, params, api_key):
    """Call a read-only YouTube Data API endpoint without ever logging the key."""
    endpoint = f"https://www.googleapis.com/youtube/v3/{resource}"
    app.logger.info("YouTube Data API request started: %s.list", resource)
    request_params = dict(params)
    request_params["key"] = api_key

    try:
        response = requests.get(
            endpoint,
            params=request_params,
            headers={"Accept": "application/json"},
            timeout=(3, 8)
        )
    except requests.RequestException as error:
        # Never log the exception text: request URLs can contain the API key.
        app.logger.warning(
            "YouTube Data API %s request failed (%s).",
            resource,
            type(error).__name__
        )
        return None

    try:
        payload = response.json()
    except ValueError:
        app.logger.warning(
            "YouTube Data API %s returned non-JSON content (HTTP %s).",
            resource,
            response.status_code
        )
        return None

    if response.status_code != 200:
        error_data = payload.get("error", {}) if isinstance(payload, dict) else {}
        errors = error_data.get("errors", []) if isinstance(error_data, dict) else []
        reason = (
            errors[0].get("reason", "unknown")
            if errors and isinstance(errors[0], dict)
            else "unknown"
        )
        app.logger.warning(
            "YouTube Data API %s failed (HTTP %s, reason=%s).",
            resource,
            response.status_code,
            reason
        )
        return None

    return payload if isinstance(payload, dict) else None


def _get_latest_video_from_youtube_api(api_key):
    """Resolve the channel's uploads playlist and return its newest accessible video."""
    channel_data = _youtube_data_api_get(
        "channels",
        {
            "part": "contentDetails",
            "forHandle": "@greenst0ne51",
            "maxResults": 1
        },
        api_key
    )
    if not channel_data:
        return None

    channels = channel_data.get("items", [])
    if not isinstance(channels, list) or not channels:
        app.logger.warning(
            "YouTube Data API did not find a channel for @greenst0ne51."
        )
        return None

    channel = channels[0] if isinstance(channels[0], dict) else {}
    uploads_playlist_id = (
        channel.get("contentDetails", {})
        .get("relatedPlaylists", {})
        .get("uploads", "")
    )
    if not uploads_playlist_id:
        app.logger.warning(
            "YouTube Data API returned no uploads playlist for @greenst0ne51."
        )
        return None

    playlist_data = _youtube_data_api_get(
        "playlistItems",
        {
            "part": "snippet,contentDetails,status",
            "playlistId": uploads_playlist_id,
            "maxResults": 5
        },
        api_key
    )
    if not playlist_data:
        return None

    items = playlist_data.get("items", [])
    if not isinstance(items, list):
        return None

    # The uploads playlist is returned in its playlist order. Skip unavailable
    # entries instead of allowing a deleted/private item to hide the next upload.
    for item in items:
        if not isinstance(item, dict):
            continue
        snippet = item.get("snippet", {})
        if not isinstance(snippet, dict):
            continue
        status = item.get("status", {})
        if isinstance(status, dict) and status.get("privacyStatus") == "private":
            continue

        resource = snippet.get("resourceId", {})
        content_details = item.get("contentDetails", {})
        video_id = ""
        if isinstance(resource, dict):
            video_id = resource.get("videoId", "")
        if not video_id and isinstance(content_details, dict):
            video_id = content_details.get("videoId", "")

        if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            continue

        published = ""
        if isinstance(content_details, dict):
            published = content_details.get("videoPublishedAt", "")
        if not published:
            published = snippet.get("publishedAt", "")

        return {
            "id": video_id,
            "title": snippet.get("title") or "Neuestes Video",
            "published": published,
            "url": f"https://www.youtube.com/watch?v={video_id}"
        }

    app.logger.warning(
        "YouTube Data API found the uploads playlist but no accessible video in its first five entries."
    )
    return None


def get_latest_youtube_video():
    """Fetch the latest public upload, with HTML fallback and visible diagnostics."""
    now = time.monotonic()
    with _YOUTUBE_CACHE_LOCK:
        if now < _YOUTUBE_CACHE["expires"]:
            return _YOUTUBE_CACHE["video"]

        video = None
        page_video = None
        page_response = None

        # Prefer the official YouTube Data API when a server-side key is configured.
        # If it fails, retain the consent-aware public Atom/HTML fallback below.
        youtube_api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
        if youtube_api_key:
            app.logger.info("YOUTUBE_API_KEY detected; using the official YouTube Data API.")
            try:
                video = _get_latest_video_from_youtube_api(youtube_api_key)
            except Exception as error:
                # Keep malformed/unexpected API responses from breaking page views.
                # Log only the exception type; never log a request URL or API key.
                app.logger.warning(
                    "YouTube Data API response processing failed (%s).",
                    type(error).__name__
                )
                video = None

            if video:
                app.logger.info(
                    "Latest YouTube upload resolved through Data API: %s (%s)",
                    video["title"],
                    video["id"]
                )
                _YOUTUBE_CACHE["video"] = video
                _YOUTUBE_CACHE["expires"] = time.monotonic() + YOUTUBE_CACHE_TTL
                return video
            app.logger.warning(
                "YouTube Data API did not return a video; trying the public feed fallback."
            )

        if not youtube_api_key:
            app.logger.warning(
                "YOUTUBE_API_KEY is not set in the backend environment; using the public-feed fallback."
            )

        channel_id = os.getenv("YOUTUBE_CHANNEL_ID", "").strip()
        if channel_id and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id):
            app.logger.warning("Ignoring invalid YOUTUBE_CHANNEL_ID value.")
            channel_id = ""

        page_headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,de;q=0.8"
        }
        feed_headers = {
            "User-Agent": page_headers["User-Agent"],
            "Accept": "application/atom+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": page_headers["Accept-Language"]
        }

        # YouTube redirects anonymous server-side requests to consent.youtube.com
        # unless a consent state is present. Match yt-dlp's public-browsing
        # behavior: SOCS=CAI means consent has been accepted (no login required).
        youtube_session = requests.Session()
        youtube_session.cookies.set(
            "SOCS", "CAI", domain=".youtube.com", path="/", secure=True
        )

        try:
            # An explicit ID skips HTML scraping entirely. Otherwise resolve the
            # immutable channel ID from both the Videos tab and the channel page.
            if not channel_id:
                page_urls = (
                    YOUTUBE_CHANNEL_URL + "/videos",
                    YOUTUBE_CHANNEL_URL
                )
                for page_url in page_urls:
                    try:
                        response = youtube_session.get(
                            page_url,
                            headers=page_headers,
                            timeout=(5, 10)
                        )
                        response.raise_for_status()
                        if _is_youtube_consent_response(response):
                            app.logger.warning(
                                "YouTube still returned its consent interstitial for %s "
                                "after sending SOCS=CAI (final URL: %s).",
                                page_url,
                                response.url
                            )
                            continue
                        page_response = response
                        channel_id = _extract_youtube_channel_id(response.text) or ""
                        page_video = _extract_latest_video_from_youtube_page(response.text)
                        if channel_id or page_video:
                            break
                    except requests.RequestException as error:
                        app.logger.warning(
                            "YouTube channel page request failed (%s): %s",
                            page_url,
                            error
                        )

            # This is the endpoint that returns Atom video entries. The /xml/feeds/
            # path is used as the WebSub topic URL, not as the feed-fetch URL.
            if channel_id:
                try:
                    feed_response = youtube_session.get(
                        YOUTUBE_FEED_URL,
                        params={"channel_id": channel_id},
                        headers=feed_headers,
                        timeout=(5, 10)
                    )
                    feed_response.raise_for_status()
                    if _is_youtube_consent_response(feed_response):
                        app.logger.warning(
                            "YouTube returned a consent interstitial instead of the Atom feed "
                            "for channel %s (final URL: %s).",
                            channel_id,
                            feed_response.url
                        )
                    else:
                        video = _extract_latest_video_from_youtube_feed(feed_response.content)
                        if video is None:
                            app.logger.warning(
                                "YouTube feed returned no valid video entries for channel %s (HTTP %s).",
                                channel_id,
                                feed_response.status_code
                            )
                except (requests.RequestException, ET.ParseError, ValueError, TypeError) as error:
                    app.logger.warning(
                        "YouTube Atom feed request or parsing failed for channel %s: %s",
                        channel_id,
                        error
                    )
            else:
                app.logger.warning(
                    "Could not resolve the YouTube channel ID from %s. "
                    "Set YOUTUBE_CHANNEL_ID in the service environment as a stable override.",
                    YOUTUBE_CHANNEL_URL
                )

            # HTML parsing is the fallback for feed outages or channels for which
            # YouTube has temporarily stopped returning Atom entries.
            if video is None:
                video = page_video
            if video is None and page_response is not None:
                video = _extract_latest_video_from_youtube_page(page_response.text)
                if video is None:
                    app.logger.warning(
                        "YouTube channel HTML was reachable but contained no recognized latest-video data (HTTP %s, URL %s).",
                        page_response.status_code,
                        page_response.url
                    )

        except Exception:
            # A YouTube outage must never prevent the website itself from loading.
            app.logger.exception("Unexpected error while resolving the latest YouTube upload.")
            video = None

        if video:
            app.logger.info(
                "Latest YouTube upload resolved: %s (%s)",
                video["title"],
                video["id"]
            )
        _YOUTUBE_CACHE["video"] = video
        _YOUTUBE_CACHE["expires"] = time.monotonic() + (YOUTUBE_CACHE_TTL if video else 120)
        return video

UPLOAD_FOLDER = os.path.abspath(os.path.join(BASE_DIR, 'uploads'))
DOWNLOAD_FOLDER = UPLOAD_FOLDER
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
PUSH_SUBSCRIPTIONS_FILE = os.path.abspath(os.path.join(BASE_DIR, 'push_subscriptions.json'))

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['DOWNLOAD_FOLDER'] = DOWNLOAD_FOLDER
# app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100 MB
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

SERVER_IP4 = ""
SERVER_IP6 = ""
try:
    SERVER_IP4 = requests.get("https://api.ipify.org?format=json", timeout=3).json()["ip"]
except: pass
try:
    SERVER_IP6 = requests.get("https://api64.ipify.org?format=json", timeout=3).json()["ip"]
except: pass

# ================= TURNSTILE PRÜFUNG =================
def verify_turnstile(token, remote_ip):
    if not TURNSTILE_SECRET_KEY:
        return True
    try:
        res = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={
                "secret": TURNSTILE_SECRET_KEY,
                "response": token,
                "remoteip": remote_ip
            },
            timeout=5
        )
        outcome = res.json()
        return outcome.get("success", False)
    except Exception as e:
        print(f"[Turnstile Fehler] {e}", flush=True)
        return False

# ================= RATE LIMITING & CLEANUP =================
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

def cleanup_uploads_folder():
    folder = app.config['UPLOAD_FOLDER']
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
    folder = app.config['UPLOAD_FOLDER']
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

    # Gunicorn/uWSGI or Flask's reloader can import this module more than once.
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

start_scheduled_cleanup()

# ================= WEB PUSH HELFER =================
def load_push_subscriptions():
    if os.path.exists(PUSH_SUBSCRIPTIONS_FILE):
        try:
            with open(PUSH_SUBSCRIPTIONS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []
    return []

def save_push_subscriptions(subscriptions):
    try:
        with open(PUSH_SUBSCRIPTIONS_FILE, 'w', encoding='utf-8') as f:
            json.dump(subscriptions, f, indent=2)
    except Exception:
        pass

def send_web_push_notifications(title, message, target_url="/download"):
    try:
        from pywebpush import webpush, WebPushException
    except ImportError as e:
        print(f"[Push Fehler] {e}", flush=True)
        return

    subscriptions = load_push_subscriptions()
    if not subscriptions:
        return

    priv_key = VAPID_PRIVATE_KEY
    if not os.path.isabs(priv_key):
        priv_key = os.path.join(BASE_DIR, priv_key)

    if not os.path.exists(priv_key):
        return

    payload = json.dumps({
        "title": title,
        "body": message,
        "url": target_url
    })

    remaining_subscriptions = []
    has_changes = False

    for sub in subscriptions:
        try:
            res = webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=priv_key,
                vapid_claims={"sub": VAPID_CLAIM_EMAIL}
            )
            remaining_subscriptions.append(sub)
        except WebPushException as ex:
            if ex.response is not None and ex.response.status_code in (404, 410):
                has_changes = True
            else:
                remaining_subscriptions.append(sub)
        except Exception as ex:
            remaining_subscriptions.append(sub)

    if has_changes:
        save_push_subscriptions(remaining_subscriptions)

# ================= ROUTES =================

@app.route('/')
def root_page():
    return render_template('index.html', latest_video=get_latest_youtube_video())


@app.route('/minecraft')
def minecraft_page():
    return render_template('minecraft.html')


@app.route('/satisfactory')
def satisfactory_page():
    return render_template('satisfactory.html')


@app.route('/assetto-corsa')
@app.route('/openlane')
def assetto_corsa_page():
    return render_template('assetto_corsa.html')


@app.route('/bio')
@app.route('/biografie')
def bio_page():
    return render_template('bio.html', latest_video=get_latest_youtube_video())

@app.route('/sw.js')
def service_worker():
    response = send_from_directory(app.static_folder, 'sw.js')
    response.headers['Service-Worker-Allowed'] = '/'
    return response

@app.route('/robots.txt')
@app.route('/sitemap.xml')
def static_from_root():
    return send_from_directory(app.static_folder, request.path[1:])

@app.route('/vpn51')
def vpn51_page():
    return render_template('vpn51.html', turnstile_sitekey=TURNSTILE_SITEKEY)

@app.route('/impressum')
def impressum_page():
    return render_template('impressum.html')

@app.route('/datenschutz')
def datenschutz_page():
    return render_template('datenschutz.html')

@app.route('/tos')
def tos_page():
    return render_template('tos.html')

@app.route('/upload', methods=['GET', 'POST'])
def upload_page():
    client_id = get_upload_client_id()

    if request.method == 'POST':
        if is_rate_limited(client_id):
            abort(429)

        raw_files = []
        for key in request.files:
            raw_files.extend(request.files.getlist(key))

        files = [f for f in raw_files if f and f.filename != '']

        if not files:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'message': 'Keine Dateien empfangen.'}), 400
            return render_template('upload.html', message="Keine Datei ausgewählt.", success=False)

        custom_name_raw = request.form.get('custom_name', '').strip()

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

            save_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(save_path)
            os.utime(save_path, None)
            count += 1
            uploaded_names.append(filename)

        cleanup_uploads_folder()

        if count > 0:
            push_title = "Neuer Datei-Upload"
            if count == 1:
                push_body = f"Datei '{uploaded_names[0]}' wurde hochgeladen."
            else:
                push_body = f"{count} neue Dateien wurden hochgeladen."
            send_web_push_notifications(push_title, push_body, "/download")

        msg = f"{count} Datei(en) erfolgreich hochgeladen."
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': True, 'message': msg})

        return render_template('upload.html', message=msg, success=True)

    return render_template('upload.html')

@app.route('/download')
def download_page():
    return render_template('download.html')

# Temporary routes for Multimedia

MM_UPLOAD_DIR = os.path.abspath(os.path.join(BASE_DIR, 'mm_uploads'))
os.makedirs(MM_UPLOAD_DIR, exist_ok=True)

@app.route('/multimedia-login', methods=["GET", "POST"])
def multimedia_login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        turnstile_token = request.form.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

        if TURNSTILE_SECRET_KEY and not verify_turnstile(turnstile_token, client_ip):
            return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY, error="Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter).")

        valid = check_password_hash(UPLOAD_PASSWORD_HASH, password) if UPLOAD_PASSWORD_HASH else False

        if valid:
            session['mm_logged_in'] = True
            return redirect(url_for('multimedia_login'))
        return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY, error="Zutritt verweigert! Falsches Passwort.")

    if not session.get('mm_logged_in'):
        return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY)
    return render_template('multimedia_login.html', logged_in=True)

@app.route('/multimedia-upload', methods=['GET', 'POST'])
def multimedia_upload():
    if not session.get('mm_logged_in'):
        return redirect(url_for('multimedia_login'))

    client_id = get_upload_client_id()

    if request.method == 'POST':
        if is_rate_limited(client_id):
            abort(429)

        raw_files = []
        for key in request.files:
            raw_files.extend(request.files.getlist(key))

        files = [f for f in raw_files if f and f.filename != '']

        if not files:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'message': 'Keine Dateien empfangen.'}), 400
            return render_template('multimedia_upload.html', message="Keine Datei ausgewählt.", success=False)

        custom_name_raw = request.form.get('custom_name', '').strip()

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

            save_path = os.path.join(MM_UPLOAD_DIR, filename)
            file.save(save_path)
            os.utime(save_path, None)
            count += 1
            uploaded_names.append(filename)

        msg = f"{count} Datei(en) erfolgreich hochgeladen."
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': True, 'message': msg})

        return render_template('multimedia_upload.html', message=msg, success=True)

    return render_template('multimedia_upload.html')

@app.route('/multimedia-download')
def multimedia_download():
    if not session.get('mm_logged_in'):
        return redirect(url_for('multimedia_login'))
    return render_template('multimedia_download.html')

@app.route('/multimedia-download/api/files', methods=['GET'])
def mm_api_list_files():
    if not session.get('mm_logged_in'):
        return redirect(url_for('multimedia_login'))
    folder = MM_UPLOAD_DIR
    file_list = []
    if os.path.exists(folder):
        for fname in os.listdir(folder):
            fpath = os.path.join(folder, fname)
            if os.path.isfile(fpath) and not fname.startswith('.'):
                stat = os.stat(fpath)
                file_list.append({
                    'name': fname,
                    'size': stat.st_size,
                    'mtime': stat.st_mtime
                })
    return jsonify(file_list)

@app.route('/multimedia-download/file/<path:filename>', methods=['GET'])
def mm_download_file(filename):
    if not session.get('mm_logged_in'):
        return redirect(url_for('multimedia_login'))
    try:
        return send_from_directory(
            MM_UPLOAD_DIR,
            filename,
            as_attachment=True
        )
    except FileNotFoundError:
        abort(404)

def _start_zip_job(source_dir, namespace):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'message': 'Ungültige Anfrage.'}), 400
    if namespace in {'public', 'multimedia'} and TURNSTILE_SECRET_KEY:
        token = request.headers.get('X-Turnstile-Token', '') or data.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)
        if not token or not verify_turnstile(token, client_ip):
            return jsonify({'success': False, 'message': 'Sicherheitsüberprüfung fehlgeschlagen.'}), 400
    try:
        job_id = download_zip_manager.create_job(source_dir, data.get('files'), namespace,
            download_name='greenstone51_downloads.zip')
        return jsonify({'success': True, 'job_id': job_id}), 202
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code
    except OSError:
        app.logger.exception('Could not create ZIP download job (%s).', namespace)
        return jsonify({'success': False, 'message': 'Das ZIP-Archiv konnte serverseitig nicht vorbereitet werden.'}), 503


def _zip_job_status(job_id, namespace):
    try:
        return jsonify(download_zip_manager.get_status(job_id, namespace))
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code


def _zip_job_cancel(job_id, namespace):
    try:
        return jsonify(download_zip_manager.cancel_job(job_id, namespace))
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code


def _zip_job_file(job_id, namespace):
    lease_fd = None
    try:
        archive_path, download_name, lease_fd = download_zip_manager.get_archive(job_id, namespace)
        response = send_file(archive_path, mimetype='application/zip', as_attachment=True,
            download_name=download_name, conditional=False, max_age=0)
        response.headers['Cache-Control'] = 'private, no-store'
        response.call_on_close(lambda: download_zip_manager.release_download(job_id, lease_fd))
        return response
    except ZipJobError as error:
        if lease_fd is not None:
            download_zip_manager.release_download(job_id, lease_fd)
        return jsonify({'success': False, 'message': error.message}), error.status_code
    except Exception:
        if lease_fd is not None:
            download_zip_manager.release_download(job_id, lease_fd)
        app.logger.exception('Could not stream ZIP download job %s.', job_id)
        return jsonify({'success': False, 'message': 'Das ZIP-Archiv konnte nicht ausgeliefert werden.'}), 500


@app.route('/multimedia-download/zip', methods=['POST'])
def mm_download_zip():
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _start_zip_job(MM_UPLOAD_DIR, 'multimedia')


@app.route('/multimedia-download/zip/<job_id>/status', methods=['GET'])
def mm_download_zip_status(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_status(job_id, 'multimedia')


@app.route('/multimedia-download/zip/<job_id>/cancel', methods=['POST'])
def mm_download_zip_cancel(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_cancel(job_id, 'multimedia')


@app.route('/multimedia-download/zip/<job_id>/file', methods=['GET'])
def mm_download_zip_file(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_file(job_id, 'multimedia')


@app.route('/multimedia-logout')
def multimedia_logout():
    session.pop('mm_logged_in', None)
    return redirect(url_for('multimedia_login'))



@app.route('/vpn51/admin', methods=['GET', 'POST'])
def admin_page():
    if request.method == 'POST':
        password = request.form.get('password', '')
        turnstile_token = request.form.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

        if TURNSTILE_SECRET_KEY and not verify_turnstile(turnstile_token, client_ip):
            return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY, error="Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter).")

        valid = check_password_hash(ADMIN_PASSWORD_HASH, password) if ADMIN_PASSWORD_HASH else False

        if valid:
            session['logged_in'] = True
            return redirect(url_for('admin_page'))
        return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY, error="Zutritt verweigert! Falsches Passwort.")

    if not session.get('logged_in'):
        return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY)
    return render_template('admin.html', login_mode=False)

@app.route('/vpn51/logout')
def logout():
    session.pop('logged_in', None)
    session.pop('qr_access', None)
    return redirect(url_for('admin_page'))

# ================= PUSH SUBSCRIPTION API =================

@app.route('/api/push/public-key', methods=['GET'])
def get_push_public_key():
    return jsonify({'publicKey': VAPID_PUBLIC_KEY})

@app.route('/api/push/subscribe', methods=['POST'])
def push_subscribe():
    sub_data = request.get_json()
    if not sub_data or 'endpoint' not in sub_data:
        return jsonify({'success': False, 'message': 'Ungueltige Subscription-Daten.'}), 400

    subscriptions = load_push_subscriptions()
    if not any(s.get('endpoint') == sub_data.get('endpoint') for s in subscriptions):
        subscriptions.append(sub_data)
        save_push_subscriptions(subscriptions)

    return jsonify({'success': True})

@app.route('/api/push/unsubscribe', methods=['POST'])
def push_unsubscribe():
    sub_data = request.get_json()
    if not sub_data or 'endpoint' not in sub_data:
        return jsonify({'success': False, 'message': 'Ungueltige Subscription-Daten.'}), 400

    subscriptions = load_push_subscriptions()
    new_subs = [s for s in subscriptions if s.get('endpoint') != sub_data.get('endpoint')]
    save_push_subscriptions(new_subs)

    return jsonify({'success': True})

# ================= ERROR HANDLER =================

@app.errorhandler(404)
def page_not_found(e):
    return render_template('404.html'), 404

@app.errorhandler(413)
def request_entity_too_large(e):
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': False, 'message': 'Datei(en) zu groß! Maximal 100 MB.'}), 413
    return render_template('upload.html', message="Datei ist zu groß! Maximal 100 MB.", success=False), 413

@app.errorhandler(429)
def ratelimit_handler(e):
    msg = "Zu viele Upload-Versuche! Bitte warte einen Moment."
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': False, 'message': msg}), 429
    return render_template('upload.html', message=msg, success=False), 429

# ================= DOWNLOAD API ENDPOINTS =================

@app.route('/download/api/files', methods=['GET'])
def api_list_files():
    folder = app.config['DOWNLOAD_FOLDER']
    file_list = []
    if os.path.exists(folder):
        for fname in os.listdir(folder):
            fpath = os.path.join(folder, fname)
            if os.path.isfile(fpath) and not fname.startswith('.'):
                stat = os.stat(fpath)
                file_list.append({
                    'name': fname,
                    'size': stat.st_size,
                    'mtime': stat.st_mtime
                })
    return jsonify(file_list)

# Only passive formats are served inline. HTML, JavaScript and SVG remain forced
# downloads to prevent browser-active uploaded content from executing on this origin.
DOWNLOAD_INLINE_MIME_TYPES = {
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".m4v": "video/mp4",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json",
    ".cfg": "text/plain; charset=utf-8",
    ".conf": "text/plain; charset=utf-8",
    ".css": "text/plain; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
}


@app.route('/download/file/<path:filename>', methods=['GET'])
def download_file(filename):
    extension = os.path.splitext(filename)[1].lower()
    inline_mimetype = (
        DOWNLOAD_INLINE_MIME_TYPES.get(extension)
        if request.args.get("inline") == "1"
        else None
    )

    try:
        # send_from_directory/send_file keeps the file on disk and streams it
        # through Werkzeug's file wrapper. conditional=True enables Content-Length,
        # HEAD and HTTP Range responses, including for multi-gigabyte files.
        response = send_from_directory(
            app.config['DOWNLOAD_FOLDER'],
            filename,
            mimetype=inline_mimetype,
            as_attachment=inline_mimetype is None,
            conditional=True,
        )
        response.headers.setdefault("Accept-Ranges", "bytes")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except FileNotFoundError:
        abort(404)

@app.route('/download/zip', methods=['POST'])
def download_zip():
    return _start_zip_job(app.config['DOWNLOAD_FOLDER'], 'public')


@app.route('/download/zip/<job_id>/status', methods=['GET'])
def download_zip_status(job_id):
    return _zip_job_status(job_id, 'public')


@app.route('/download/zip/<job_id>/cancel', methods=['POST'])
def download_zip_cancel(job_id):
    return _zip_job_cancel(job_id, 'public')


@app.route('/download/zip/<job_id>/file', methods=['GET'])
def download_zip_file(job_id):
    return _zip_job_file(job_id, 'public')


# ================= PUBLIC API ENDPOINTS =================

@app.route('/vpn51/api/stats')
def api_stats():
    client_ip = request.headers.get('X-Forwarded-For', request.headers.get('CF-Connecting-IP', request.remote_addr))
    if client_ip and ',' in client_ip:
        client_ip = client_ip.split(',')[0].strip()

    is_protected = False
    if client_ip and client_ip not in ["127.0.0.1", "::1"]:
        if client_ip == SERVER_IP4 or client_ip == SERVER_IP6:
            is_protected = True

    ip_type = "IPv6" if client_ip and ":" in client_ip else "IPv4"

    try:
        res = subprocess.run(f"systemctl is-active {VPN_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        vpn_status = res.stdout.strip()
        vpn_online = (vpn_status == "active")
    except:
        vpn_online = False

    try:
        cmd = f"ss -tn 'sport = :{XRAY_INTERNAL_PORT}' | grep -c ESTAB"
        active_users = int(subprocess.check_output(cmd, shell=True).decode().strip())
    except:
        active_users = 0

    cpu = psutil.cpu_percent(interval=0.1)
    ram = psutil.virtual_memory().percent

    return jsonify({
        "protected": is_protected, "client_ip": client_ip, "ip_type": ip_type,
        "vpn_online": vpn_online, "active_users": active_users, "cpu": cpu, "ram": ram
    })

@app.route('/vpn51/api/login', methods=['POST'])
def api_quick_login():
    data = request.get_json() or {}
    password = data.get('password', '')
    turnstile_token = data.get('turnstile_token', '')

    client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

    if TURNSTILE_SECRET_KEY:
        if not turnstile_token or not verify_turnstile(turnstile_token, client_ip):
            return jsonify({"error": "Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter)."}), 400

    if QUICK_CONNECT_PASSWORD_HASH and check_password_hash(QUICK_CONNECT_PASSWORD_HASH, password):
        session['qr_access'] = True
        return jsonify({
            "success": True,
            "vless": VLESS_LINK,
            "note": QR_CODE_NOTE
        }), 200

    return jsonify({"error": "Falsches Passwort!"}), 401

@app.route('/vpn51/api/qrcode')
def api_qrcode():
    if not session.get('qr_access') and not session.get('logged_in'):
        return "Unauthorized", 401

    try:
        import qrcode
        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(VLESS_LINK)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return base64.b64encode(buf.getvalue()).decode('utf-8')
    except: return ""

# ================= PROTECTED ADMIN API ENDPOINTS =================

@app.route('/vpn51/api/admin/sysinfo')
def admin_sysinfo():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401

    try:
        res_uptime = subprocess.run("uptime -p", shell=True, capture_output=True, text=True)
        uptime = res_uptime.stdout.strip().replace("up ", "")
        if not uptime: uptime = "Unbekannt"
    except:
        uptime = "Unbekannt"

    try:
        res_disk = subprocess.run("df -h / | awk 'NR==2 {print $5}'", shell=True, capture_output=True, text=True)
        disk = res_disk.stdout.strip()
        if not disk: disk = "0%"
    except:
        disk = "0%"

    try:
        res_xray = subprocess.run(f"systemctl is-active {VPN_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        xray_state = res_xray.stdout.strip()
        if not xray_state: xray_state = "unknown"
    except:
        xray_state = "error"

    try:
        res_api = subprocess.run(f"systemctl is-active {API_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        api_state = res_api.stdout.strip()
        if not api_state: api_state = "unknown"
    except:
        api_state = "error"

    return jsonify({
        "uptime": uptime,
        "disk_usage": disk,
        "xray_status": xray_state,
        "api_status": api_state
    })

@app.route('/vpn51/api/admin/execute', methods=['POST'])
def admin_execute():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json()
    action = data.get("action")

    try:
        if action == "start_xray":
            subprocess.Popen(f"sudo systemctl start {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wird gestartet..."})
        elif action == "stop_xray":
            subprocess.Popen(f"sudo systemctl stop {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wurde gestoppt."})
        elif action == "restart_xray":
            subprocess.Popen(f"sudo systemctl restart {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wird neugestartet..."})

        elif action == "start_api":
            subprocess.Popen(f"sudo systemctl start {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird gestartet..."})
        elif action == "stop_api":
            subprocess.Popen(f"sleep 1 && sudo systemctl stop {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird heruntergefahren! Das Dashboard ist danach offline."})
        elif action == "restart_api":
            subprocess.Popen(f"sleep 1 && sudo systemctl restart {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird neugestartet..."})

        elif action == "reboot_server":
            subprocess.Popen("sleep 1 && sudo reboot", shell=True)
            return jsonify({"success": True, "msg": "Ubuntu-Server wird rebootet! Verbindung bricht gleich ab."})
        elif action == "shutdown_server":
            subprocess.Popen("sleep 1 && sudo poweroff", shell=True)
            return jsonify({"success": True, "msg": "Server wird heruntergefahren und ausgeschaltet."})

        return jsonify({"success": False, "msg": "Unbekannte Aktion"}), 400
    except Exception as e:
        return jsonify({"success": False, "msg": str(e)}), 500

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000)
