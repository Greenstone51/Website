import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET

import requests
from flask import current_app

from app import config as _config  # noqa: F401  (loads the root .env before environment lookups)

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
    current_app.logger.info("YouTube Data API request started: %s.list", resource)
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
        current_app.logger.warning(
            "YouTube Data API %s request failed (%s).",
            resource,
            type(error).__name__
        )
        return None

    try:
        payload = response.json()
    except ValueError:
        current_app.logger.warning(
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
        current_app.logger.warning(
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
        current_app.logger.warning(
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
        current_app.logger.warning(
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

    current_app.logger.warning(
        "YouTube Data API found the uploads playlist but no accessible video in its first five entries."
    )
    return None


def get_latest_youtube_video():
    """Fetch the latest public upload, with HTML fallback and visible diagnostics."""
    log = current_app.logger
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
            log.info("YOUTUBE_API_KEY detected; using the official YouTube Data API.")
            try:
                video = _get_latest_video_from_youtube_api(youtube_api_key)
            except Exception as error:
                # Keep malformed/unexpected API responses from breaking page views.
                # Log only the exception type; never log a request URL or API key.
                log.warning(
                    "YouTube Data API response processing failed (%s).",
                    type(error).__name__
                )
                video = None

            if video:
                log.info(
                    "Latest YouTube upload resolved through Data API: %s (%s)",
                    video["title"],
                    video["id"]
                )
                _YOUTUBE_CACHE["video"] = video
                _YOUTUBE_CACHE["expires"] = time.monotonic() + YOUTUBE_CACHE_TTL
                return video
            log.warning(
                "YouTube Data API did not return a video; trying the public feed fallback."
            )

        if not youtube_api_key:
            log.warning(
                "YOUTUBE_API_KEY is not set in the backend environment; using the public-feed fallback."
            )

        channel_id = os.getenv("YOUTUBE_CHANNEL_ID", "").strip()
        if channel_id and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id):
            log.warning("Ignoring invalid YOUTUBE_CHANNEL_ID value.")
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
                            log.warning(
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
                        log.warning(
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
                        log.warning(
                            "YouTube returned a consent interstitial instead of the Atom feed "
                            "for channel %s (final URL: %s).",
                            channel_id,
                            feed_response.url
                        )
                    else:
                        video = _extract_latest_video_from_youtube_feed(feed_response.content)
                        if video is None:
                            log.warning(
                                "YouTube feed returned no valid video entries for channel %s (HTTP %s).",
                                channel_id,
                                feed_response.status_code
                            )
                except (requests.RequestException, ET.ParseError, ValueError, TypeError) as error:
                    log.warning(
                        "YouTube Atom feed request or parsing failed for channel %s: %s",
                        channel_id,
                        error
                    )
            else:
                log.warning(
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
                    log.warning(
                        "YouTube channel HTML was reachable but contained no recognized latest-video data (HTTP %s, URL %s).",
                        page_response.status_code,
                        page_response.url
                    )

        except Exception:
            # A YouTube outage must never prevent the website itself from loading.
            log.exception("Unexpected error while resolving the latest YouTube upload.")
            video = None

        if video:
            log.info(
                "Latest YouTube upload resolved: %s (%s)",
                video["title"],
                video["id"]
            )
        _YOUTUBE_CACHE["video"] = video
        _YOUTUBE_CACHE["expires"] = time.monotonic() + (YOUTUBE_CACHE_TTL if video else 120)
        return video
