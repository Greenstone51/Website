"""Race-resistant SHA-256 helpers with async cache fills for large file listings."""
from __future__ import annotations

import hashlib
import os
import stat
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

_CACHE_LIMIT = 2048
_CACHE = OrderedDict()
_CACHE_LOCK = threading.RLock()
_PENDING = set()
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="file-sha256")


def _fingerprint(info):
    return (
        info.st_dev, info.st_ino, info.st_size,
        getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000)),
        getattr(info, "st_ctime_ns", int(info.st_ctime * 1_000_000_000)),
    )


def _remember(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = value
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


def file_sha256_stream(stream, *, use_cache=True):
    """Hash an already opened regular file and rewind the same descriptor."""
    before = os.fstat(stream.fileno())
    if not stat.S_ISREG(before.st_mode):
        raise OSError("SHA-256 ist nur für reguläre Dateien verfügbar.")
    fingerprint = _fingerprint(before)
    stream.seek(0)

    if use_cache:
        with _CACHE_LOCK:
            cached = _CACHE.get(fingerprint)
            if cached is not None:
                after = os.fstat(stream.fileno())
                if _fingerprint(after) == fingerprint:
                    _CACHE.move_to_end(fingerprint)
                    stream.seek(0)
                    return cached

    digest = hashlib.sha256()
    while True:
        block = stream.read(1024 * 1024)
        if not block:
            break
        digest.update(block)
    after = os.fstat(stream.fileno())
    if _fingerprint(after) != fingerprint:
        raise OSError("Datei wurde während der SHA-256-Berechnung verändert.")
    result = digest.hexdigest()
    stream.seek(0)
    if use_cache:
        _remember(fingerprint, result)
    return result


def file_sha256(path, *, use_cache=True):
    """Hash a path without following symlinks and detect changes while hashing."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("SHA-256 ist nur für reguläre Dateien verfügbar.")
        fingerprint = _fingerprint(info)
        if use_cache:
            with _CACHE_LOCK:
                cached = _CACHE.get(fingerprint)
                if cached is not None:
                    current = os.stat(path, follow_symlinks=False)
                    if _fingerprint(current) == fingerprint and stat.S_ISREG(current.st_mode):
                        _CACHE.move_to_end(fingerprint)
                        return cached
                    _CACHE.pop(fingerprint, None)
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            result = file_sha256_stream(stream, use_cache=use_cache)
        after = os.fstat(descriptor)
        current = os.stat(path, follow_symlinks=False)
        if (
            _fingerprint(after) != fingerprint
            or _fingerprint(current) != fingerprint
            or not stat.S_ISREG(current.st_mode)
        ):
            raise OSError("Datei wurde während der SHA-256-Berechnung verändert.")
        return result
    finally:
        os.close(descriptor)


def _hash_background(path, expected_fingerprint):
    key = (os.path.abspath(path), expected_fingerprint)
    try:
        result = file_sha256(path, use_cache=True)
        current = os.stat(path, follow_symlinks=False)
        if _fingerprint(current) == expected_fingerprint:
            _remember(key, result)
    except OSError:
        # The file may have been deleted, replaced or become unreadable.
        pass
    finally:
        with _CACHE_LOCK:
            _PENDING.discard(key)


def get_or_schedule_file_sha256(path):
    """Return (digest, state) without blocking list endpoints on large files."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return None, "unavailable"
    except OSError:
        return None, "unavailable"

    fingerprint = _fingerprint(info)
    key = (os.path.abspath(path), fingerprint)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached, "ready"
        if key in _PENDING:
            return None, "pending"
        _PENDING.add(key)
    try:
        _EXECUTOR.submit(_hash_background, path, fingerprint)
    except RuntimeError:
        with _CACHE_LOCK:
            _PENDING.discard(key)
        return None, "unavailable"
    return None, "pending"
