"""Safe, direct file responses shared by all download areas."""
import os

from flask import send_from_directory


# Keep browser-active formats (HTML, JavaScript, SVG, PDF) as attachments.
# Only passive media and plain-text formats may be rendered inline for previews.
INLINE_DOWNLOAD_MIME_TYPES = {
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


def send_direct_download(directory, filename, *, inline=False):
    """Return a disk-backed response with length, HEAD and byte-range support."""
    extension = os.path.splitext(filename)[1].lower()
    inline_mimetype = INLINE_DOWNLOAD_MIME_TYPES.get(extension) if inline else None
    response = send_from_directory(
        directory,
        filename,
        mimetype=inline_mimetype,
        as_attachment=inline_mimetype is None,
        conditional=True,
    )
    response.headers.setdefault("Accept-Ranges", "bytes")
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
