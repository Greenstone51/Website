"""Safe direct file responses with SHA-256 for the exact open file descriptor."""
import errno
import os
import stat

from flask import abort, request, send_file
from werkzeug.utils import safe_join

from app.services.checksums import file_sha256_stream

INLINE_DOWNLOAD_MIME_TYPES = {
    ".avif": "image/avif", ".bmp": "image/bmp", ".gif": "image/gif",
    ".ico": "image/x-icon", ".jpeg": "image/jpeg", ".jpg": "image/jpeg",
    ".png": "image/png", ".webp": "image/webp", ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".wav": "audio/wav", ".m4v": "video/mp4", ".mp4": "video/mp4",
    ".webm": "video/webm", ".csv": "text/csv; charset=utf-8",
    ".json": "application/json", ".cfg": "text/plain; charset=utf-8",
    ".conf": "text/plain; charset=utf-8", ".css": "text/plain; charset=utf-8",
    ".ini": "text/plain; charset=utf-8", ".log": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8", ".py": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8", ".yml": "text/plain; charset=utf-8",
}


def send_direct_download(directory, filename, *, inline=False):
    """Return a disk-backed response with range support and a full-file digest."""
    safe_path = safe_join(directory, filename)
    if safe_path is None:
        abort(404)

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(safe_path, flags)
    except FileNotFoundError:
        abort(404)
    except PermissionError:
        abort(403)
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.ENOENT, errno.ENOTDIR}:
            abort(404)
        raise

    stream = os.fdopen(descriptor, "rb")
    try:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            abort(404)

        checksum = file_sha256_stream(stream)
        extension = os.path.splitext(filename)[1].lower()
        inline_mimetype = INLINE_DOWNLOAD_MIME_TYPES.get(extension) if inline else None
        # A file object does not provide a reliable Content-Length to
        # send_file() on all supported Werkzeug 3.1 releases. Disable its
        # automatic conditional handling, then supply the size from the same
        # already-open descriptor for HEAD and byte-range responses.
        response = send_file(
            stream,
            mimetype=inline_mimetype,
            as_attachment=inline_mimetype is None,
            download_name=os.path.basename(filename),
            conditional=False,
            etag=False,
            last_modified=info.st_mtime,
            max_age=0,
        )
        response.content_length = info.st_size
        response.make_conditional(
            request,
            accept_ranges=True,
            complete_length=info.st_size,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Checksum-SHA256"] = checksum
        response.headers["Cache-Control"] = "private, no-store"
        response.call_on_close(stream.close)
        return response
    except Exception:
        stream.close()
        raise
