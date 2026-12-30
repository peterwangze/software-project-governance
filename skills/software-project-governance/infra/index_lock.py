"""Cross-process index lock, WAL whitelist, pending marker and replace helpers.

D1 (0.104.0) only:

* ``cross_process_lock`` is a real OS byte lock on ``.governance/.index.lock``
  (POSIX ``fcntl.flock`` / Windows ``msvcrt.locking``, configurable timeout),
  modelled after ``loop_event_log._cross_process_lock`` but with an explicit
  timeout argument.  The lock file is kept for reuse.
* ``WAL_WHITELIST`` holds ``(platform, minimum_sqlite_version)`` entries.  The
  initial target is a self-built SQLite >= 3.51.3 on Linux; Windows is not
  whitelisted.  Runtime code may enable WAL only when the running SQLite
  version and platform match an entry and ``PRAGMA journal_mode=WAL``
  succeeds; otherwise it stays in rollback journal mode.
* Replacement of the target index file uses bounded retries with increasing
  delays within ``min(remaining_budget, 10s)``.  Failure is recorded by the
  caller through ``write_pending_marker``; the read path sees the marker and
  falls back until an explicit rebuild succeeds and clears it.

Python 3.9 compatible; stdlib only.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import json
import os
import sqlite3
import sys
import tempfile
import time

INDEX_LOCK_NAME = ".index.lock"
PENDING_REBUILD_NAME = ".index.pending-rebuild"
PENDING_MARKER_SCHEMA = "governance-index-pending/1"
DEFAULT_LOCK_TIMEOUT_S = 5.0
MAX_REPLACE_RETRY_S = 10.0
REPLACE_INITIAL_DELAY_S = 0.05
REPLACE_MAX_DELAY_S = 0.5
REPLACE_DELAY_FACTOR = 1.5

# (platform, minimum sqlite version).  Windows is deliberately excluded; the
# pair enters the whitelist only after the D1 PR verifies WAL on the
# self-built SQLite >= 3.51.3 Linux job (design section 4.4).
WAL_WHITELIST = (
    ("linux", "3.51.3"),
)


class LockTimeoutError(TimeoutError):
    """Raised when the cross-process index lock cannot be acquired in time."""


def utc_now():
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def lock_path(governance_root):
    return os.path.join(str(governance_root), INDEX_LOCK_NAME)


def pending_marker_path(governance_root):
    return os.path.join(str(governance_root), PENDING_REBUILD_NAME)


def parse_version(text):
    """Numeric version tuple from e.g. ``3.51.3`` (suffixes ignored)."""
    parts = []
    for piece in str(text or "").split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def platform_name(platform=None):
    if platform is None:
        platform = sys.platform
    return str(platform or "")


def wal_whitelisted(sqlite_version=None, platform=None):
    """True only when platform + SQLite version match a whitelist entry."""
    version = parse_version(
        sqlite3.sqlite_version if sqlite_version is None else sqlite_version)
    current = platform_name(platform).lower()
    if not version:
        return False
    for entry_platform, minimum in WAL_WHITELIST:
        target = entry_platform.lower()
        matched_platform = (
            current == target
            or (target == "linux" and current.startswith("linux"))
        )
        if matched_platform and version >= parse_version(minimum):
            return True
    return False


def _try_lock_posix(fd):
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_posix(fd):
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def _try_lock_windows(fd):
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _unlock_windows(fd):
    import msvcrt
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


@contextlib.contextmanager
def cross_process_lock(path, timeout_s=DEFAULT_LOCK_TIMEOUT_S,
                       poll_interval_s=0.01):
    """Acquire an exclusive cross-process byte lock on ``path``.

    Raises ``LockTimeoutError`` when ``timeout_s`` elapses.  The caller owns
    the parent directory; it is created if missing.  The lock file stays.
    """
    path = str(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        timeout = float(timeout_s)
    except (TypeError, ValueError):
        timeout = 0.0
    if timeout < 0:
        timeout = 0.0
    window = sys.platform.lower().startswith("win")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline = time.monotonic() + timeout
    acquired = False
    try:
        while True:
            try:
                if window:
                    _try_lock_windows(fd)
                else:
                    _try_lock_posix(fd)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (None, errno.EACCES, errno.EAGAIN,
                                     errno.EDEADLK, 13, 36, 35):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LockTimeoutError(
                        "index lock timeout after {0:.3f}s: {1}".format(
                            timeout, path)) from exc
                time.sleep(min(poll_interval_s, remaining))
        yield
    finally:
        if acquired:
            try:
                if window:
                    _unlock_windows(fd)
                else:
                    _unlock_posix(fd)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def write_json_atomic(path, payload):
    """Write UTF-8 JSON atomically (temp file in the same directory)."""
    path = str(path)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, temp = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def write_pending_marker(governance_root, payload):
    marker = pending_marker_path(governance_root)
    body = dict(payload or {})
    body.setdefault("schema", PENDING_MARKER_SCHEMA)
    body.setdefault("written_at", utc_now())
    write_json_atomic(marker, body)
    return marker


def read_pending_marker(governance_root):
    marker = pending_marker_path(governance_root)
    if not os.path.isfile(marker):
        return None
    try:
        with open(marker, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        return {"present": True, "invalid": True, "error_detail": str(exc)}
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["present"] = True
        return payload
    return {"present": True, "invalid": True, "value": payload}


def clear_pending_marker(governance_root, retries=3, delay_s=0.01):
    """Remove the pending-rebuild marker with finite retries.

    Returns True when the marker is absent afterwards (including when it was
    already absent) and False when unlink kept failing and the marker still
    exists.  Callers must inspect the return value and the marker state.
    """
    marker = pending_marker_path(governance_root)
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            os.unlink(marker)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(max(0.0, float(delay_s)))
    return not os.path.exists(marker)


def cleanup_sidecars(db_path):
    """Remove rollback-journal/WAL sidecar files (best effort).

    Low-level helper: callers must not use it on a WAL target that active
    readers may still be using.  Target preparation is handled by the index
    layer before replacement (see ``governance_index._prepare_target_for_replace``).
    """
    for suffix in ("-journal", "-wal", "-shm"):
        candidate = str(db_path) + suffix
        try:
            os.unlink(candidate)
        except OSError:
            pass


def replace_with_retry(source, target, deadline,
                       initial_delay_s=REPLACE_INITIAL_DELAY_S,
                       max_delay_s=REPLACE_MAX_DELAY_S,
                       factor=REPLACE_DELAY_FACTOR,
                       replace_func=None, sleep_func=None):
    """Replace ``target`` with ``source`` with increasing-delay retries.

    ``deadline`` is an absolute ``time.monotonic()`` value.  Returns
    ``(ok, attempts, last_error)``.  The first attempt always runs even when
    the deadline has already passed.
    """
    if replace_func is None:
        replace_func = os.replace
    if sleep_func is None:
        sleep_func = time.sleep
    delay = float(initial_delay_s)
    attempts = 0
    last_error = None
    while True:
        attempts += 1
        try:
            replace_func(source, target)
            return True, attempts, None
        except OSError as exc:
            last_error = exc
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, attempts, last_error
        pause = min(delay, remaining, max_delay_s)
        sleep_func(max(0.0, pause))
        delay = min(delay * factor, max_delay_s)


def replace_target_db(temp_path, target_path, deadline):
    """Replace target with temp (bounded retry); only temp sidecars are cleaned.

    Target sidecar handling (in particular WAL files in use by concurrent
    readers) is coordinated by the caller before calling this function; this
    function never unlinks target sidecars.
    """
    cleanup_sidecars(temp_path)
    return replace_with_retry(temp_path, target_path, deadline)
