"""D1 read-only SQLite projection index with incremental freshness checks.

This is the standalone index layer delivered by 0.104.0 D1.  It provides
``build``, ``refresh``, ``status`` and ``query`` subcommands and a small
library API used by later slices (D2/D3).  It does not change bootstrap or the
existing search entry.

Design anchors (docs/architecture/governance-records-evolution-design.md):

* section 4.2/7.1 data model: ``records``, ``relations``, ``records_fts``
  (unicode61), ``records_fts_cjk`` (CJK bigram shadow), ``source_fingerprints``
  and ``index_meta``; ``records.text`` is kept (DEC-698).
* section 4.4 concurrency: a real cross-process lock guards every write;
  read connections are short-lived with
  ``busy_timeout = min(remaining_budget, 5s)``; rollback reads use
  ``mode=ro`` and clean WAL roots use ``mode=ro&immutable=1`` without sidecar
  writes, while non-empty WAL frames (or an unavailable read-only open) fall
  back to source parsing with a structured status.  Rebuilds write a temp
  file, pass ``quick_check`` and atomically replace the target with bounded
  retries; failure writes the pending-rebuild marker (cleared after the next
  successful rebuild and the clear result is verified).
* FTS capability consistency: refresh/read validation compares runtime
  ``caps.fts5`` with ``index_meta.fts5``; a mismatch triggers a full rebuild
  under current capabilities or a structured fallback, never a stale FTS
  table reported as fresh.
* WAL is never the default: runtime enables it only when the SQLite version
  and platform are in ``index_lock.WAL_WHITELIST`` and the PRAGMA succeeds.

Python 3.9 compatible (no match, PEP 604 unions, pairwise, zip(strict=),
sqlite3.autocommit).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

import index_corpus  # noqa: E402
import index_lock  # noqa: E402

SCHEMA_VERSION = 1
SCRIPT_VERSION = "governance_index.py@0.104.0-d1.2"
STATUS_ERROR = 'error'
INDEX_FILENAME = ".index.sqlite"
DEFAULT_BUDGET_MS = 3000
MAX_READ_BUSY_TIMEOUT_MS = 5000
MAX_REPLACE_RETRY_S = index_lock.MAX_REPLACE_RETRY_S
BUILD_SCHEMA = "governance-index-build/1"
REFRESH_SCHEMA = "governance-index-refresh/1"
STATUS_SCHEMA = "governance-index-status/1"
QUERY_SCHEMA = "governance-index-query/1"
CAPABILITY_SCHEMA = "governance-index-capabilities/1"
TEMP_BUILD_PREFIX = ".index.build-"
REQUIRED_TABLES = (
    "records", "relations", "source_fingerprints", "index_meta",
)
FTS_TABLES = ("records_fts", "records_fts_cjk")
ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")

RECORD_COLUMNS = (
    "id", "kind", "family", "task_id", "unit_id", "date",
    "source_path", "line_start", "line_end", "row_sha256", "brief", "text",
)
HIT_SELECT_COLUMNS = (
    "rowid, id, kind, family, task_id, unit_id, date, source_path, "
    "line_start, line_end, row_sha256, brief"
)
CREATE_TABLES_SQL = (
    "CREATE TABLE records("
    "id TEXT, kind TEXT NOT NULL, family TEXT NOT NULL, "
    "task_id TEXT, unit_id TEXT, date TEXT, source_path TEXT NOT NULL, "
    "line_start INTEGER NOT NULL, line_end INTEGER NOT NULL, "
    "row_sha256 TEXT NOT NULL, brief TEXT NOT NULL, text TEXT NOT NULL)",
    "CREATE TABLE relations("
    "src_id TEXT, rel_type TEXT, dst_id TEXT)",
    "CREATE TABLE source_fingerprints("
    "path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, "
    "size INTEGER NOT NULL, sha256 TEXT NOT NULL)",
    "CREATE TABLE index_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE INDEX ix_records_id ON records(id)",
    "CREATE INDEX ix_records_source ON records(source_path)",
    "CREATE INDEX ix_relations_src ON relations(src_id)",
    "CREATE INDEX ix_relations_dst ON relations(dst_id)",
)
FTS_TABLE_SQL = (
    "CREATE VIRTUAL TABLE records_fts USING fts5("
    "text, content='records', content_rowid='rowid', "
    "tokenize='unicode61')",
    "CREATE VIRTUAL TABLE records_fts_cjk USING fts5("
    "text, content='', tokenize='unicode61')",
)


class _CorruptIndexError(Exception):
    """Internal signal that the current index must be fully rebuilt."""


class _WalUncheckpointedError(Exception):
    """WAL sidecar has uncheckpointed frames; read path falls back to source."""


class _ReadOnlyUnavailableError(Exception):
    """The strict read-only open could not be established."""


class _SourceUnstableError(Exception):
    """A source file kept changing while its snapshot was being read."""


def utc_now():
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def index_path_for(governance_root, index_path=None):
    if index_path is not None:
        return os.path.abspath(str(index_path))
    return os.path.join(os.path.abspath(str(governance_root)), INDEX_FILENAME)


def resolve_governance_root(project_root=".", governance_dir=None):
    if governance_dir is not None:
        return os.path.abspath(str(governance_dir))
    return os.path.join(os.path.abspath(str(project_root)), ".governance")


def probe_fts5():
    """True when this Python's SQLite can create an FTS5 virtual table."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE probe_fts USING fts5(text)")
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


def detect_capabilities(sqlite_version=None, platform=None):
    version = sqlite_version or sqlite3.sqlite_version
    plat = platform or sys.platform
    return {
        "schema": CAPABILITY_SCHEMA,
        "sqlite_version": version,
        "platform": plat,
        "fts5": probe_fts5(),
        "wal_whitelisted": index_lock.wal_whitelisted(version, plat),
    }


def _resolve_capabilities(overrides=None):
    caps = detect_capabilities()
    if overrides:
        for key, value in overrides.items():
            if value is not None:
                caps[key] = value
    return caps


def _wal_allowed():
    return index_lock.wal_whitelisted()


def _set_journal_mode(conn, allow_wal):
    """Enable WAL only when allowed and the PRAGMA succeeds; else rollback."""
    if allow_wal:
        try:
            row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if row and str(row[0]).lower() == "wal":
                check = conn.execute("PRAGMA journal_mode").fetchone()
                if check and str(check[0]).lower() == "wal":
                    return "wal"
        except sqlite3.Error:
            pass
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.Error:
            pass
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else "delete"
        except sqlite3.Error:
            return "delete"
    try:
        row = conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        if row and str(row[0]).lower():
            return str(row[0]).lower()
    except sqlite3.Error:
        pass
    try:
        row = conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else "delete"
    except sqlite3.Error:
        return "delete"


def _remaining_ms(deadline):
    return max(0.0, (deadline - time.monotonic()) * 1000.0)


def read_busy_timeout_ms(budget_ms, max_ms=MAX_READ_BUSY_TIMEOUT_MS):
    """busy_timeout = min(remaining budget, 5s)."""
    try:
        value = float(budget_ms)
    except (TypeError, ValueError):
        value = 0.0
    if value < 0:
        value = 0.0
    return int(min(value, max_ms))


def _remaining_busy_timeout_ms(deadline):
    return int(min(_remaining_ms(deadline), MAX_READ_BUSY_TIMEOUT_MS))


def _db_uses_wal(db_path):
    """Read the SQLite header write/read version bytes for WAL mode."""
    try:
        with open(db_path, "rb") as handle:
            header = handle.read(20)
    except OSError:
        return False
    return len(header) >= 20 and (header[18] == 2 or header[19] == 2)


def _connect_readonly(db_path, busy_timeout_ms):
    """Open the index for read-only access without touching sidecars.

    Rollback databases use ``mode=ro``.  A WAL-mode database is readable
    without any sidecar writes only when the WAL is absent or empty (all
    frames checkpointed), so it is opened with ``mode=ro&immutable=1``.
    When a non-empty ``-wal`` exists (uncheckpointed frames, active writer or
    crash residue) or the strict read-only open fails, callers fall back to
    source parsing with a structured status instead of opening a writable
    connection (never ``query_only`` on a writable handle).
    """
    timeout_s = max(0.0, busy_timeout_ms / 1000.0)
    absolute = os.path.abspath(db_path)
    if _db_uses_wal(absolute):
        wal_path = absolute + "-wal"
        if os.path.exists(wal_path):
            try:
                wal_size = os.path.getsize(wal_path)
            except OSError as exc:
                raise _ReadOnlyUnavailableError(
                    "wal sidecar unreadable: " + _error_message(exc)) from exc
            if wal_size > 0:
                raise _WalUncheckpointedError(
                    "WAL has %d uncheckpointed bytes" % wal_size)
        uri = Path(absolute).as_uri() + "?mode=ro&immutable=1"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=timeout_s)
            try:
                conn.execute(
                    "PRAGMA busy_timeout=%d" % int(max(0, busy_timeout_ms)))
            except sqlite3.Error:
                conn.close()
                raise
            return conn
        except sqlite3.Error as exc:
            raise _ReadOnlyUnavailableError(_error_message(exc)) from exc
    uri = Path(absolute).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout_s)
    try:
        conn.execute("PRAGMA busy_timeout=%d" % int(max(0, busy_timeout_ms)))
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _connect_writable(db_path, busy_timeout_ms):
    timeout_s = max(0.0, busy_timeout_ms / 1000.0)
    conn = sqlite3.connect(db_path, timeout=timeout_s)
    try:
        conn.execute("PRAGMA busy_timeout=%d" % int(max(0, busy_timeout_ms)))
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _error_message(exc):
    return "%s: %s" % (type(exc).__name__, exc)


def _is_busy_error(exc):
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _table_names(conn):
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
    ).fetchall()
    return set(row[0] for row in rows)


def _read_meta(conn):
    try:
        rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
    except sqlite3.Error:
        return {}
    return dict((key, value) for key, value in rows)


def _write_meta(conn, values):
    conn.executemany(
        "INSERT OR REPLACE INTO index_meta(key, value) VALUES(?, ?)",
        [(str(key), str(value)) for key, value in values.items()],
    )


def _create_schema(conn, include_fts):
    for statement in CREATE_TABLES_SQL:
        conn.execute(statement)
    if include_fts:
        for statement in FTS_TABLE_SQL:
            conn.execute(statement)


SOURCE_READ_ATTEMPTS = 3


def _read_source_file(governance_root, rel_path):
    """Read one source file with an fd/path-consistent snapshot.

    An append between ``read()`` and the old trailing ``stat()`` could store
    old content with a new fingerprint (false fresh).  Here ``fstat`` is
    taken before and after the read on the same descriptor, and the path stat
    is cross-checked; any mismatch retries, and persistent churn raises
    ``_SourceUnstableError`` (the index is not updated with an inconsistent
    snapshot).
    """
    full = os.path.join(str(governance_root), *rel_path.split("/"))
    for _attempt in range(SOURCE_READ_ATTEMPTS):
        try:
            with open(full, "rb") as handle:
                before = os.fstat(handle.fileno())
                raw = handle.read()
                after_fd = os.fstat(handle.fileno())
            after_path = os.stat(full)
        except OSError:
            raise
        before_key = (before.st_mtime_ns, before.st_size)
        fd_key = (after_fd.st_mtime_ns, after_fd.st_size)
        path_key = (after_path.st_mtime_ns, after_path.st_size)
        if (before_key == fd_key == path_key
                and len(raw) == after_fd.st_size):
            rows = index_corpus.parse_file(governance_root, rel_path, raw=raw)
            return {
                "path": rel_path,
                "mtime_ns": after_fd.st_mtime_ns,
                "size": after_fd.st_size,
                "sha256": index_corpus.sha256_bytes(raw),
                "rows": rows,
            }
    raise _SourceUnstableError(
        "source changed while reading: %s" % rel_path)


def _record_tuple(row):
    return (
        row.get("id"), row.get("kind"), row.get("family"),
        row.get("task_id"), row.get("unit_id"), row.get("date"),
        row.get("source_path"), row.get("line_start"), row.get("line_end"),
        row.get("row_sha256"), row.get("brief"), row.get("text"),
    )


def _insert_records_bulk(conn, start_rowid, rows):
    values = []
    for offset, row in enumerate(rows):
        values.append((start_rowid + offset,) + _record_tuple(row))
    if values:
        conn.executemany(
            "INSERT INTO records(rowid, " + ", ".join(RECORD_COLUMNS) + ") "
            "VALUES (" + ",".join("?" * (len(RECORD_COLUMNS) + 1)) + ")",
            values,
        )
    return start_rowid + len(rows)


def _insert_fts_bulk(conn, start_rowid, rows, include_fts):
    if not include_fts:
        return
    u61_values = []
    cjk_values = []
    for offset, row in enumerate(rows):
        if row.get("kind") == "ref":
            continue
        rowid = start_rowid + offset
        text = row.get("text") or ""
        u61_values.append((rowid, text))
        shadow = index_corpus.cjk_shadow_text(text)
        if shadow:
            cjk_values.append((rowid, shadow))
    if u61_values:
        conn.executemany(
            "INSERT INTO records_fts(rowid, text) VALUES(?, ?)", u61_values)
    if cjk_values:
        conn.executemany(
            "INSERT INTO records_fts_cjk(rowid, text) VALUES(?, ?)",
            cjk_values)


def _insert_fts_full(conn, start_rowid, rows, include_fts):
    """Bulk FTS load for the temp build.

    The external-content u61 table is populated in one SQL pass over the
    records table; the contentless CJK shadow table takes precomputed spaced
    character strings.  Both exclude kind='ref' rows.
    """
    if not include_fts:
        return
    conn.execute(
        "INSERT INTO records_fts(rowid, text) "
        "SELECT rowid, text FROM records WHERE kind != 'ref'")
    cjk_values = []
    for offset, row in enumerate(rows):
        if row.get("kind") == "ref":
            continue
        shadow = index_corpus.cjk_shadow_text(row.get("text") or "")
        if shadow:
            cjk_values.append((start_rowid + offset, shadow))
    if cjk_values:
        conn.executemany(
            "INSERT INTO records_fts_cjk(rowid, text) VALUES(?, ?)",
            cjk_values)


def _insert_relations(conn, relations):
    if relations:
        conn.executemany(
            "INSERT INTO relations(src_id, rel_type, dst_id) VALUES(?,?,?)",
            relations)


def _quick_check(conn):
    rows = conn.execute("PRAGMA quick_check").fetchall()
    return [row[0] for row in rows]


def _build_payload(schema, ok, status, reason, target, gov, caps,
                   journal_mode, built_at, started, extra=None):
    payload = {
        "schema": schema,
        "ok": bool(ok),
        "status": status,
        "reason": reason,
        "index_path": target,
        "governance_root": gov,
        "script_version": SCRIPT_VERSION,
        "schema_version": str(SCHEMA_VERSION),
        "sqlite_version": caps.get("sqlite_version", sqlite3.sqlite_version),
        "journal_mode": journal_mode,
        "built_at": built_at,
        "seconds": round(time.monotonic() - started, 4),
        "capabilities": caps,
    }
    if extra:
        payload.update(extra)
    return payload


def _write_temp_index(temp_path, loaded, caps, built_at, allow_wal):
    """Build the complete schema+data into ``temp_path``; return meta info."""
    conn = _connect_writable(temp_path, 0)
    try:
        # Temp-only fast load: no rollback journal is written while building;
        # the final mode is restored below (DELETE, or WAL only if whitelisted).
        conn.execute("PRAGMA page_size=8192")
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA cache_size=-131072")
        include_fts = bool(caps.get("fts5"))
        _create_schema(conn, include_fts)
        if include_fts:
            for table in FTS_TABLES:
                conn.execute(
                    "INSERT INTO %s(%s, rank) VALUES('automerge', 0)"
                    % (table, table))
        all_rows = []
        for entry in loaded:
            all_rows.extend(entry["rows"])
        relations = index_corpus.extract_relations(all_rows)
        next_rowid = _insert_records_bulk(conn, 1, all_rows)
        _insert_fts_full(conn, 1, all_rows, include_fts)
        _insert_relations(conn, relations)
        conn.executemany(
            "INSERT OR REPLACE INTO source_fingerprints"
            "(path, mtime_ns, size, sha256) VALUES(?,?,?,?)",
            [(entry["path"], entry["mtime_ns"], entry["size"],
              entry["sha256"]) for entry in loaded],
        )
        conn.commit()
        checks = _quick_check(conn)
        if checks != ["ok"]:
            raise _CorruptIndexError(
                "temp quick_check failed: %s" % "; ".join(map(str, checks)))
        journal_mode = _set_journal_mode(conn, allow_wal)
        meta = {
            "schema_version": str(SCHEMA_VERSION),
            "sqlite_version": sqlite3.sqlite_version,
            "journal_mode": journal_mode,
            "built_at": built_at,
            "updated_at": built_at,
            "generator": SCRIPT_VERSION,
            "fts5": "1" if include_fts else "0",
            "record_count": str(next_rowid - 1),
            "relation_count": str(len(relations)),
            "source_file_count": str(len(loaded)),
        }
        _write_meta(conn, meta)
        conn.commit()
        if journal_mode == "wal":
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        return {
            "records": next_rowid - 1,
            "relations": len(relations),
            "source_files": len(loaded),
            "journal_mode": journal_mode,
            "meta": meta,
            "loaded": loaded,
        }
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _cleanup_stale_build_files(directory):
    try:
        names = os.listdir(str(directory))
    except OSError:
        return
    for name in names:
        if not name.startswith(TEMP_BUILD_PREFIX):
            continue
        target = os.path.join(str(directory), name)
        if os.path.isfile(target):
            try:
                os.unlink(target)
            except OSError:
                pass
        index_lock.cleanup_sidecars(target)


def _sidecars_present(db_path):
    for suffix in ("-wal", "-shm"):
        if os.path.exists(str(db_path) + suffix):
            return True
    return False


def _prepare_target_for_replace(target, deadline):
    """Coordinate target sidecars safely before replacing the main file.

    * Missing target or rollback-mode target: clearing stale sidecars cannot
      disturb a WAL reader (rollback readers use only the main file snapshot).
    * WAL target with no sidecars: replacement is safe (readers using the
      product's immutable/ro read path hold no sidecar locks).
    * WAL target with sidecars: never unlink them directly.  Use SQLite's own
      WAL checkpoint/recovery under the index write lock; if an active reader
      keeps ``-shm``/``-wal`` alive, retry within ``deadline`` and fail with a
      structured pending_rebuild marker instead of deleting live sidecars.
    """
    if not os.path.isfile(target):
        index_lock.cleanup_sidecars(target)
        return True, None
    if not _db_uses_wal(target):
        index_lock.cleanup_sidecars(target)
        return True, None
    if not _sidecars_present(target):
        return True, None
    last_error = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, last_error or OSError(
                "wal_sidecars_busy: WAL sidecars still present")
        busy_ms = int(min(max(0.0, remaining) * 1000.0, 500))
        try:
            conn = _connect_writable(target, busy_ms)
        except sqlite3.Error as exc:
            last_error = exc
        else:
            try:
                row = conn.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if row and int(row[0]) != 0:
                    last_error = sqlite3.OperationalError(
                        "wal_sidecars_busy: checkpoint busy")
                else:
                    last_error = None
            except sqlite3.Error as exc:
                last_error = exc
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        if not _sidecars_present(target):
            return True, None
        pause = min(0.05, max(0.0, deadline - time.monotonic()))
        if pause > 0:
            time.sleep(pause)


def _rebuild_locked(gov, target, caps, deadline, reason, built_at, started,
                    schema):
    temp_dir = os.path.dirname(target) or "."
    _cleanup_stale_build_files(gov)
    if os.path.abspath(temp_dir) != os.path.abspath(gov):
        _cleanup_stale_build_files(temp_dir)
    temp_path = None
    try:
        os.makedirs(temp_dir, exist_ok=True)
        try:
            corpus = index_corpus.corpus_files(gov)
            loaded = [_read_source_file(gov, rel) for rel in corpus]
        except _SourceUnstableError as exc:
            return _build_payload(
                schema, False, STATUS_ERROR, "source_unstable", target, gov, caps,
                None, built_at, started,
                {"error_detail": str(exc), "source_stale": True})
        except OSError as exc:
            return _build_payload(
                schema, False, STATUS_ERROR, "source_read_error", target, gov,
                caps, None, built_at, started, {"error_detail": _error_message(exc)})
        fd, temp_path = tempfile.mkstemp(
            prefix=TEMP_BUILD_PREFIX, suffix=".sqlite", dir=temp_dir)
        os.close(fd)
        allow_wal = bool(_wal_allowed())
        built = _write_temp_index(
            temp_path, loaded, caps, built_at, allow_wal)
        wal_sidecar = temp_path + "-wal"
        if os.path.exists(wal_sidecar) and os.path.getsize(wal_sidecar) > 0:
            raise _CorruptIndexError("uncheckpointed WAL sidecar remains")
        replace_seconds = min(
            max(0.0, deadline - time.monotonic()), MAX_REPLACE_RETRY_S)
        replace_deadline = time.monotonic() + replace_seconds
        prepared, prep_error = _prepare_target_for_replace(
            target, replace_deadline)
        if prepared:
            ok, attempts, last_error = index_lock.replace_target_db(
                temp_path, target, replace_deadline)
        else:
            ok, attempts, last_error = False, 0, prep_error
        if ok:
            cleared = index_lock.clear_pending_marker(gov)
            marker_after = index_lock.read_pending_marker(gov)
            if marker_after is not None:
                try:
                    index_lock.write_pending_marker(gov, {
                        "reason": "marker_clear_failed",
                        "error_detail": "pending marker still present after rebuild",
                        "index_path": target,
                        "script_version": SCRIPT_VERSION,
                        "built_at": built_at,
                    })
                except OSError:
                    pass
                extra = {
                    "records": built["records"],
                    "relations": built["relations"],
                    "source_files": built["source_files"],
                    "replaced": True,
                    "replace_attempts": attempts,
                    "cleared": bool(cleared),
                    "error_detail": "pending marker still present after rebuild",
                }
                return _build_payload(
                    schema, False, "pending_rebuild", "marker_clear_failed",
                    target, gov, caps, built["journal_mode"], built_at,
                    started, extra)
            extra = {
                "records": built["records"],
                "relations": built["relations"],
                "source_files": built["source_files"],
                "replaced": True,
                "replace_attempts": attempts,
                "cleared": bool(cleared),
            }
            return _build_payload(
                schema, True, "rebuilt" if schema == REFRESH_SCHEMA else "built",
                reason, target, gov, caps, built["journal_mode"], built_at,
                started, extra)
        marker = None
        marker_write_error = None
        last_error_text = (
            _error_message(last_error) if last_error else "unknown")
        try:
            marker = index_lock.write_pending_marker(gov, {
                "reason": "replace_failed",
                "error_detail": last_error_text,
                "attempts": attempts,
                "index_path": target,
                "script_version": SCRIPT_VERSION,
                "built_at": built_at,
            })
        except OSError as exc:
            marker_write_error = _error_message(exc)
        extra = {
            "records": built["records"],
            "relations": built["relations"],
            "source_files": built["source_files"],
            "replaced": False,
            "replace_attempts": attempts,
            "error_detail": last_error_text,
            "pending_rebuild_marker": marker,
        }
        if marker_write_error:
            extra["marker_write_error"] = marker_write_error
        return _build_payload(
            schema, False, "pending_rebuild", "replace_failed", target, gov,
            caps, built["journal_mode"], built_at, started, extra)
    except _CorruptIndexError as exc:
        return _build_payload(
            schema, False, STATUS_ERROR, "temp_quick_check_failed", target, gov,
            caps, None, built_at, started, {"error_detail": str(exc)})
    except _SourceUnstableError as exc:
        return _build_payload(
            schema, False, STATUS_ERROR, "source_unstable", target, gov, caps,
            None, built_at, started,
            {"error_detail": str(exc), "source_stale": True})
    except OSError as exc:
        return _build_payload(
            schema, False, STATUS_ERROR, "io_error", target, gov, caps, None,
            built_at, started, {"error_detail": _error_message(exc)})
    except sqlite3.Error as exc:
        return _build_payload(
            schema, False, STATUS_ERROR, "temp_build_failed", target, gov, caps,
            None, built_at, started, {"error_detail": _error_message(exc)})
    finally:
        if temp_path:
            for suffix in ("", "-journal", "-wal", "-shm"):
                candidate = temp_path + suffix
                if os.path.exists(candidate):
                    try:
                        os.unlink(candidate)
                    except OSError:
                        pass


def build_index(governance_root, index_path=None, *, capabilities=None,
                budget_ms=DEFAULT_BUDGET_MS, now=None):
    """Explicit full rebuild (temp file, quick_check, atomic replace)."""
    started = time.monotonic()
    deadline = started + max(0.0, float(budget_ms)) / 1000.0
    gov = os.path.abspath(str(governance_root))
    target = index_path_for(gov, index_path)
    built_at = now or utc_now()
    caps = _resolve_capabilities(capabilities)
    if not os.path.isdir(gov):
        return _build_payload(
            BUILD_SCHEMA, False, "governance_missing", "governance_missing",
            target, gov, caps, None, built_at, started)
    try:
        with index_lock.cross_process_lock(
                index_lock.lock_path(gov),
                timeout_s=max(0.0, deadline - time.monotonic())):
            return _rebuild_locked(
                gov, target, caps, deadline, "explicit_build", built_at,
                started, BUILD_SCHEMA)
    except index_lock.LockTimeoutError as exc:
        return _build_payload(
            BUILD_SCHEMA, False, "busy", "lock_timeout", target, gov, caps,
            None, built_at, started, {"error_detail": str(exc)})
    except OSError as exc:
        return _build_payload(
            BUILD_SCHEMA, False, STATUS_ERROR, "lock_error", target, gov, caps,
            None, built_at, started, {"error_detail": _error_message(exc)})


def _inspect_writable(target, caps, deadline):
    """Check an existing index for refresh.  Returns (state, detail, meta)."""
    busy_ms = _remaining_busy_timeout_ms(deadline)
    try:
        conn = _connect_writable(target, busy_ms)
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return "busy", str(exc), {}
        return "corrupt", _error_message(exc), {}
    except sqlite3.DatabaseError as exc:
        return "corrupt", _error_message(exc), {}
    try:
        tables = _table_names(conn)
        missing = [name for name in REQUIRED_TABLES if name not in tables]
        if missing:
            return "corrupt", "missing tables: %s" % ",".join(missing), {}
        meta = _read_meta(conn)
        if str(meta.get("schema_version")) != str(SCHEMA_VERSION):
            return "schema_mismatch", "schema_version=%s" % meta.get(
                "schema_version"), meta
        meta_fts = str(meta.get("fts5") or "")
        runtime_fts = "1" if caps.get("fts5") else "0"
        if meta_fts not in ("0", "1"):
            return "schema_mismatch", "invalid fts5 meta=%s" % meta.get(
                "fts5"), meta
        if meta_fts != runtime_fts:
            return "capability_mismatch", "fts5 runtime=%s meta=%s" % (
                runtime_fts, meta_fts), meta
        if runtime_fts == "1":
            missing_fts = [
                name for name in FTS_TABLES if name not in tables]
            if missing_fts:
                return "corrupt", "missing tables: %s" % ",".join(
                    missing_fts), meta
        else:
            unexpected = [name for name in FTS_TABLES if name in tables]
            if unexpected:
                return "corrupt", "unexpected FTS tables with fts5=0: %s" % (
                    ",".join(unexpected)), meta
        checks = _quick_check(conn)
        if checks != ["ok"]:
            return "corrupt", "quick_check: %s" % "; ".join(map(str, checks)), meta
        return "ok", None, meta
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return "busy", str(exc), {}
        return "corrupt", _error_message(exc), {}
    except sqlite3.DatabaseError as exc:
        return "corrupt", _error_message(exc), {}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _fingerprint_diff(conn, gov):
    stored_rows = conn.execute(
        "SELECT path, mtime_ns, size FROM source_fingerprints").fetchall()
    stored = dict((row[0], (row[1], row[2])) for row in stored_rows)
    corpus = index_corpus.corpus_files(gov)
    current = index_corpus.stat_sources(gov, corpus)
    corpus_set = set(corpus)
    added = sorted(path for path in corpus if path not in stored)
    removed = sorted(path for path in stored if path not in corpus_set)
    changed = sorted(
        path for path in corpus
        if path in stored and path in current
        and stored[path] != current[path])
    return added, changed, removed


def _delete_source_rows(conn, path, include_fts):
    rows = conn.execute(
        "SELECT rowid, kind, text FROM records WHERE source_path=?",
        (path,)).fetchall()
    if include_fts:
        for rowid, kind, text in rows:
            if kind == "ref":
                continue
            conn.execute(
                "INSERT INTO records_fts(records_fts, rowid, text) "
                "VALUES('delete', ?, ?)", (rowid, text))
            shadow = index_corpus.cjk_shadow_text(text or "")
            if shadow:
                conn.execute(
                    "INSERT INTO records_fts_cjk(records_fts_cjk, rowid, text) "
                    "VALUES('delete', ?, ?)", (rowid, shadow))
    conn.execute("DELETE FROM records WHERE source_path=?", (path,))
    return len(rows)


def _rebuild_relations_from_records(conn):
    title_rows = conn.execute(
        "SELECT id, source_path FROM records "
        "WHERE kind = 'title' AND id IS NOT NULL").fetchall()
    try:
        ref_rows = conn.execute(
            "SELECT id, kind, text, source_path FROM records "
            "WHERE id IS NOT NULL AND (kind = 'ref' "
            "OR text LIKE '%refs[%')").fetchall()
    except sqlite3.Error:
        return 0
    minimal = [{
        "id": row[0], "kind": "title", "text": "", "source_path": row[1],
    } for row in title_rows]
    minimal.extend({
        "id": row[0], "kind": row[1], "text": row[2], "source_path": row[3],
    } for row in ref_rows)
    relations = index_corpus.extract_relations(minimal)
    conn.execute("DELETE FROM relations")
    _insert_relations(conn, relations)
    return len(relations)


def _incremental_refresh(gov, target, caps, deadline, updated_at, started):
    busy_ms = _remaining_busy_timeout_ms(deadline)
    try:
        conn = _connect_writable(target, busy_ms)
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return _build_payload(
                REFRESH_SCHEMA, False, "busy", "write_busy", target, gov,
                caps, None, updated_at, started, {"error_detail": str(exc)})
        raise _CorruptIndexError(_error_message(exc))
    except sqlite3.DatabaseError as exc:
        raise _CorruptIndexError(_error_message(exc))
    try:
        added, changed, removed = _fingerprint_diff(conn, gov)
        meta = _read_meta(conn)
        runtime_fts = "1" if caps.get("fts5") else "0"
        meta_fts = str(meta.get("fts5") or "")
        if meta_fts != runtime_fts:
            raise _CorruptIndexError(
                "capability_mismatch: fts5 runtime=%s meta=%s" % (
                    runtime_fts, meta_fts))
        journal_mode = meta.get("journal_mode")
        if not added and not changed and not removed:
            return _build_payload(
                REFRESH_SCHEMA, True, "fresh", "no_changes", target, gov,
                caps, journal_mode, meta.get("built_at"), started, {
                    "added_files": [], "changed_files": [], "removed_files": [],
                    "added": 0, "changed": 0, "removed": 0,
                    "records": int(meta.get("record_count") or 0),
                    "relations": int(meta.get("relation_count") or 0),
                    "updated_at": meta.get("updated_at"),
                })
        include_fts = runtime_fts == "1"
        parsed = []
        for rel in sorted(set(added + changed)):
            parsed.append(_read_source_file(gov, rel))
        try:
            conn.execute("BEGIN IMMEDIATE")
            for rel in removed + changed:
                _delete_source_rows(conn, rel, include_fts)
            for rel in removed:
                conn.execute(
                    "DELETE FROM source_fingerprints WHERE path=?", (rel,))
            for entry in parsed:
                rowid = conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM records").fetchone()[0]
                next_rowid = _insert_records_bulk(
                    conn, rowid + 1, entry["rows"])
                _insert_fts_bulk(conn, rowid + 1, entry["rows"], include_fts)
                conn.execute(
                    "INSERT OR REPLACE INTO source_fingerprints"
                    "(path, mtime_ns, size, sha256) VALUES(?,?,?,?)",
                    (entry["path"], entry["mtime_ns"], entry["size"],
                     entry["sha256"]))
            relation_count = _rebuild_relations_from_records(conn)
            record_count = conn.execute(
                "SELECT COUNT(*) FROM records").fetchone()[0]
            source_count = conn.execute(
                "SELECT COUNT(*) FROM source_fingerprints").fetchone()[0]
            _write_meta(conn, {
                "updated_at": updated_at,
                "record_count": str(record_count),
                "relation_count": str(relation_count),
                "source_file_count": str(source_count),
            })
            conn.commit()
        except sqlite3.Error:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        return _build_payload(
            REFRESH_SCHEMA, True, "refreshed", "incremental", target, gov,
            caps, journal_mode, meta.get("built_at"), started, {
                "added_files": sorted(added), "changed_files": sorted(changed),
                "removed_files": sorted(removed),
                "added": len(added), "changed": len(changed),
                "removed": len(removed),
                "records": int(record_count),
                "relations": int(relation_count),
                "updated_at": updated_at,
            })
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return _build_payload(
                REFRESH_SCHEMA, False, "busy", "write_busy", target, gov,
                caps, None, updated_at, started, {"error_detail": str(exc)})
        raise _CorruptIndexError(_error_message(exc))
    except _SourceUnstableError as exc:
        return _build_payload(
            REFRESH_SCHEMA, False, STATUS_ERROR, "source_unstable", target, gov,
            caps, None, updated_at, started,
            {"error_detail": str(exc), "source_stale": True})
    except OSError as exc:
        return _build_payload(
            REFRESH_SCHEMA, False, STATUS_ERROR, "source_read_error", target, gov,
            caps, None, updated_at, started, {"error_detail": _error_message(exc)})
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def refresh_index(governance_root, index_path=None, *, capabilities=None,
                  budget_ms=DEFAULT_BUDGET_MS, now=None):
    """Incremental refresh; corrupt/schema-mismatched index triggers rebuild."""
    started = time.monotonic()
    deadline = started + max(0.0, float(budget_ms)) / 1000.0
    gov = os.path.abspath(str(governance_root))
    target = index_path_for(gov, index_path)
    updated_at = now or utc_now()
    caps = _resolve_capabilities(capabilities)
    if not os.path.isdir(gov):
        return _build_payload(
            REFRESH_SCHEMA, False, "governance_missing", "governance_missing",
            target, gov, caps, None, updated_at, started)
    try:
        with index_lock.cross_process_lock(
                index_lock.lock_path(gov),
                timeout_s=max(0.0, deadline - time.monotonic())):
            marker = index_lock.read_pending_marker(gov)
            if marker is not None:
                return _rebuild_locked(
                    gov, target, caps, deadline, "pending_rebuild",
                    updated_at, started, REFRESH_SCHEMA)
            if not os.path.isfile(target):
                return _rebuild_locked(
                    gov, target, caps, deadline, "missing", updated_at,
                    started, REFRESH_SCHEMA)
            state, detail, _meta = _inspect_writable(target, caps, deadline)
            if state == "busy":
                return _build_payload(
                    REFRESH_SCHEMA, False, "busy", "inspect_busy", target, gov,
                    caps, None, updated_at, started, {"error_detail": detail})
            if state in ("corrupt", "schema_mismatch",
                         "capability_mismatch"):
                return _rebuild_locked(
                    gov, target, caps, deadline, state, updated_at, started,
                    REFRESH_SCHEMA)
            try:
                return _incremental_refresh(
                    gov, target, caps, deadline, updated_at, started)
            except _CorruptIndexError as exc:
                rebuild_reason = (
                    "capability_mismatch"
                    if "capability_mismatch" in str(exc) else "corrupt")
                return _rebuild_locked(
                    gov, target, caps, deadline, rebuild_reason, updated_at,
                    started, REFRESH_SCHEMA)
    except index_lock.LockTimeoutError as exc:
        return _build_payload(
            REFRESH_SCHEMA, False, "busy", "lock_timeout", target, gov, caps,
            None, updated_at, started, {"error_detail": str(exc)})
    except OSError as exc:
        return _build_payload(
            REFRESH_SCHEMA, False, STATUS_ERROR, "lock_error", target, gov, caps,
            None, updated_at, started, {"error_detail": _error_message(exc)})


def _hit_from_row(row):
    rowid, rid, kind, family, task_id, unit_id, date, source, line_start, \
        line_end, row_sha, brief = row
    return {
        "id": rid,
        "kind": kind,
        "family": family,
        "task_id": task_id,
        "task": task_id,
        "unit_id": unit_id,
        "date": date,
        "path": source,
        "line": line_start,
        "line_end": line_end,
        "row_sha256": row_sha,
        "brief": brief,
    }


def _exact_id_select(conn, query, limit):
    sql = (
        "SELECT " + HIT_SELECT_COLUMNS + " FROM records "
        "WHERE id = ? AND kind != 'ref' ORDER BY rowid LIMIT ?")
    return conn.execute(sql, (query, limit)).fetchall()


def _literal_scan_select(conn, query, limit):
    escaped = (
        query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))
    pattern = "%" + escaped + "%"
    sql = (
        "SELECT " + HIT_SELECT_COLUMNS + " FROM records "
        "WHERE kind != 'ref' AND (text LIKE ? ESCAPE '\\' "
        "OR brief LIKE ? ESCAPE '\\') ORDER BY rowid LIMIT ?")
    return conn.execute(sql, (pattern, pattern, limit)).fetchall()


def _literal_fallback(conn, query, limit, reason):
    rows = list(_exact_id_select(conn, query, limit))
    seen = set(row[0] for row in rows)
    for row in _literal_scan_select(conn, query, limit):
        if row[0] in seen:
            continue
        rows.append(row)
        seen.add(row[0])
        if len(rows) >= limit:
            break
    return rows[:limit], "fallback", reason


def _fts_quote(text):
    return '"%s"' % str(text).replace('"', '""')


def _u61_expression(query, phrase=False):
    raw_tokens = ASCII_TOKEN_RE.findall(query)
    if phrase:
        if not raw_tokens:
            return ""
        # Keep the original token sequence (no dedup): collapsing FEAT-1-1
        # to "FEAT 1" would lose adjacency and could match FEAT-1.
        return _fts_quote(" ".join(raw_tokens))
    tokens = [token for token in raw_tokens if len(token) >= 2]
    if not tokens:
        return ""
    seen = []
    for token in tokens:
        if token not in seen:
            seen.append(token)
    return " OR ".join(_fts_quote(token) for token in seen)


def _cjk_expression(query):
    phrases = []
    for run in index_corpus.CJK_RUN_RE.findall(query):
        if len(run) == 1:
            phrase = _fts_quote(run)
            if phrase not in phrases:
                phrases.append(phrase)
            continue
        for index in range(len(run) - 1):
            phrase = _fts_quote(run[index] + " " + run[index + 1])
            if phrase not in phrases:
                phrases.append(phrase)
    return " OR ".join(phrases)


def _fts_scores(conn, table, expression, fetch_limit):
    if not expression:
        return {}
    sql = (
        "SELECT rowid, bm25(%s) FROM %s WHERE %s MATCH ? "
        "ORDER BY bm25(%s) LIMIT ?" % (table, table, table, table))
    try:
        rows = conn.execute(sql, (expression, fetch_limit)).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    return dict((row[0], float(row[1])) for row in rows)


def _fetch_hits_by_rowids(conn, rowids):
    if not rowids:
        return {}
    placeholders = ",".join("?" * len(rowids))
    rows = conn.execute(
        "SELECT " + HIT_SELECT_COLUMNS + " FROM records WHERE rowid IN (%s)"
        % placeholders, rowids).fetchall()
    return dict((row[0], row) for row in rows)


def _fts_search(conn, query, limit, id_phrase=False):
    per_table_limit = max(limit * 5, 20)
    u61 = _fts_scores(
        conn, "records_fts", _u61_expression(query, phrase=id_phrase),
        per_table_limit)
    if u61 is None:
        return None
    cjk = _fts_scores(
        conn, "records_fts_cjk", _cjk_expression(query), per_table_limit)
    if cjk is None:
        return None
    combined = {}
    for scores in (u61, cjk):
        for rowid, score in scores.items():
            combined[rowid] = combined.get(rowid, 0.0) + score
    if not combined:
        return []
    ordered = sorted(combined.items(), key=lambda item: (item[1], item[0]))
    top_rowids = [rowid for rowid, _score in ordered[:limit]]
    rows_by_rowid = _fetch_hits_by_rowids(conn, top_rowids)
    return [rows_by_rowid[rowid] for rowid in top_rowids
            if rowid in rows_by_rowid]


def _search_connection(conn, caps, query, limit):
    text = (query or "").strip()
    if not text:
        return [], "fallback", "short_query"
    if len(text) < 3:
        rows, mode, reason = _literal_fallback(conn, text, limit, "short_query")
        return rows, mode, reason
    id_shape = bool(index_corpus.ID_PAT.match(text))
    if id_shape:
        # Only a non-empty exact id match short-circuits.  ID-shaped non-record
        # words (UTF-8, SHA-256) and unknown ids continue to FTS/literal
        # fallback; the FTS expression uses an adjacent-token phrase so an
        # unknown DEC-999 does not match every DEC row.
        rows = _exact_id_select(conn, text, limit)
        if rows:
            return rows, "exact", None
    if not caps.get("fts5"):
        rows, mode, reason = _literal_fallback(conn, text, limit, "no_fts5")
        return rows, mode, reason
    try:
        rows = _fts_search(conn, text, limit, id_phrase=id_shape)
    except sqlite3.DatabaseError:
        raise
    if rows is None:
        rows, mode, reason = _literal_fallback(conn, text, limit, "no_fts5")
        return rows, mode, reason
    if not rows:
        rows, mode, reason = _literal_fallback(conn, text, limit, "empty_fts")
        return rows, mode, reason
    return rows, "fts", None


def _validate_read_index(conn, caps):
    tables = _table_names(conn)
    missing = [name for name in REQUIRED_TABLES if name not in tables]
    if missing:
        return "corrupt", "missing tables: %s" % ",".join(missing), {}
    meta = _read_meta(conn)
    if str(meta.get("schema_version")) != str(SCHEMA_VERSION):
        return "schema_mismatch", "schema_version=%s" % meta.get(
            "schema_version"), meta
    meta_fts = str(meta.get("fts5") or "")
    runtime_fts = "1" if caps.get("fts5") else "0"
    if meta_fts not in ("0", "1"):
        return "schema_mismatch", "invalid fts5 meta=%s" % meta.get(
            "fts5"), meta
    if meta_fts != runtime_fts:
        return "capability_mismatch", "fts5 runtime=%s meta=%s" % (
            runtime_fts, meta_fts), meta
    if runtime_fts == "1":
        missing_fts = [name for name in FTS_TABLES if name not in tables]
        if missing_fts:
            return "corrupt", "missing tables: %s" % ",".join(missing_fts), meta
    else:
        unexpected = [name for name in FTS_TABLES if name in tables]
        if unexpected:
            return "corrupt", "unexpected FTS tables with fts5=0: %s" % (
                ",".join(unexpected)), meta
    return "ok", None, meta


def _status_payload(status, gov, target, caps, extra=None):
    payload = {
        "schema": STATUS_SCHEMA,
        "schema_version": str(SCHEMA_VERSION),
        "status": status,
        "index_path": target,
        "governance_root": gov,
        "index_exists": bool(os.path.isfile(target)),
        "pending_rebuild": bool(
            index_lock.read_pending_marker(gov) is not None),
        "script_version": SCRIPT_VERSION,
        "capabilities": caps,
    }
    if extra:
        payload.update(extra)
    return payload


def status_index(governance_root, index_path=None, *,
                 capabilities=None, budget_ms=DEFAULT_BUDGET_MS):
    """Read-only status: missing/pending_rebuild/corrupt/stale/fresh/busy."""
    started = time.monotonic()
    deadline = started + max(0.0, float(budget_ms)) / 1000.0
    gov = os.path.abspath(str(governance_root))
    target = index_path_for(gov, index_path)
    caps = _resolve_capabilities(capabilities)
    if not os.path.isdir(gov):
        return _status_payload("governance_missing", gov, target, caps)
    marker = index_lock.read_pending_marker(gov)
    if marker is not None:
        return _status_payload(
            "pending_rebuild", gov, target, caps,
            {"pending_marker": marker})
    if not os.path.isfile(target):
        return _status_payload("missing", gov, target, caps)
    busy_ms = _remaining_busy_timeout_ms(deadline)
    try:
        conn = _connect_readonly(target, busy_ms)
    except _WalUncheckpointedError as exc:
        return _status_payload(
            "wal_uncheckpointed", gov, target, caps,
            {"reason": "wal_uncheckpointed", "error_detail": str(exc),
             "read_fallback": True})
    except _ReadOnlyUnavailableError as exc:
        return _status_payload(
            "readonly_unavailable", gov, target, caps,
            {"reason": "readonly_unavailable", "error_detail": str(exc),
             "read_fallback": True})
    except sqlite3.OperationalError as exc:
        status = "busy" if _is_busy_error(exc) else "corrupt"
        return _status_payload(status, gov, target, caps,
                               {"error_detail": _error_message(exc)})
    except sqlite3.DatabaseError as exc:
        return _status_payload(
            "corrupt", gov, target, caps, {"error_detail": _error_message(exc)})
    try:
        state, detail, meta = _validate_read_index(conn, caps)
        if state != "ok":
            return _status_payload(
                state, gov, target, caps, {"error_detail": detail, "meta": meta})
        try:
            checks = _quick_check(conn)
        except sqlite3.OperationalError as exc:
            status = "busy" if _is_busy_error(exc) else "corrupt"
            return _status_payload(status, gov, target, caps,
                                   {"error_detail": _error_message(exc)})
        if checks != ["ok"]:
            return _status_payload(
                "corrupt", gov, target, caps,
                {"error_detail": "quick_check: %s" % "; ".join(map(str, checks)),
                 "meta": meta})
        added, changed, removed = _fingerprint_diff(conn, gov)
        record_count = conn.execute(
            "SELECT COUNT(*) FROM records").fetchone()[0]
        hit_count = conn.execute(
            "SELECT COUNT(*) FROM records WHERE kind != 'ref'").fetchone()[0]
        relation_count = conn.execute(
            "SELECT COUNT(*) FROM relations").fetchone()[0]
        status = "fresh" if not (added or changed or removed) else "stale"
        extra = {
            "meta": meta,
            "counts": {
                "records": record_count,
                "hit_records": hit_count,
                "relations": relation_count,
                "source_files": len(
                    index_corpus.corpus_files(gov)),
            },
            "freshness": {
                "fresh": status == "fresh",
                "added": added, "changed": changed, "removed": removed,
                "added_count": len(added),
                "changed_count": len(changed),
                "removed_count": len(removed),
            },
            "busy_timeout_ms": busy_ms,
        }
        return _status_payload(status, gov, target, caps, extra)
    except sqlite3.OperationalError as exc:
        status = "busy" if _is_busy_error(exc) else "corrupt"
        return _status_payload(status, gov, target, caps,
                               {"error_detail": _error_message(exc)})
    except sqlite3.DatabaseError as exc:
        return _status_payload(
            "corrupt", gov, target, caps, {"error_detail": _error_message(exc)})
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _source_fallback_hits(governance_root, query, limit, errors=None):
    text = (query or "").strip()
    if not text:
        return []
    corpus = index_corpus.corpus_files(governance_root)
    rows = index_corpus.parse_corpus(governance_root, corpus, errors=errors)
    hits = []
    seen = set()
    lowered = text.lower()
    for row in rows:
        if row.get("kind") == "ref":
            continue
        if text in (row.get("id") or "") or lowered in (row.get("text") or "").lower():
            key = (row.get("source_path"), row.get("line_start"))
            if key in seen:
                continue
            seen.add(key)
            hits.append({
                "id": row.get("id"),
                "kind": row.get("kind"),
                "family": row.get("family"),
                "task_id": row.get("task_id"),
                "task": row.get("task_id"),
                "unit_id": row.get("unit_id"),
                "date": row.get("date"),
                "path": row.get("source_path"),
                "line": row.get("line_start"),
                "line_end": row.get("line_end"),
                "row_sha256": row.get("row_sha256"),
                "brief": row.get("brief"),
            })
            if len(hits) >= limit:
                break
    return hits


def _query_payload(query, status, mode, fallback_reason, rows, limit,
                   started, busy_timeout_ms, extra=None):
    hits = [row if isinstance(row, dict) else _hit_from_row(row)
            for row in rows]
    payload = {
        "schema": QUERY_SCHEMA,
        "query": query,
        "status": status,
        "mode": mode,
        "fallback_reason": fallback_reason,
        "hits": hits,
        "count": len(hits),
        "limit": limit,
        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 3),
        "busy_timeout_ms": busy_timeout_ms,
        "script_version": SCRIPT_VERSION,
    }
    if extra:
        payload.update(extra)
    return payload


def query_index(governance_root, query, index_path=None, *, limit=5,
                budget_ms=DEFAULT_BUDGET_MS, capabilities=None):
    """Read-only query with freshness precheck, FTS+fallback and busy handling."""
    started = time.monotonic()
    deadline = started + max(0.0, float(budget_ms)) / 1000.0
    gov = os.path.abspath(str(governance_root))
    target = index_path_for(gov, index_path)
    caps = _resolve_capabilities(capabilities)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 5
    if limit <= 0:
        limit = 5

    def degraded(status, reason, busy_ms=None):
        source_errors = []
        rows = _source_fallback_hits(gov, query, limit, errors=source_errors)
        extra = {"capabilities": caps, "source_errors": source_errors}
        if source_errors:
            extra["source_skipped_count"] = len(source_errors)
        return _query_payload(
            query, status, "source_fallback", reason, rows, limit, started,
            busy_ms if busy_ms is not None else read_busy_timeout_ms(
                _remaining_ms(deadline)),
            extra)

    if not os.path.isdir(gov):
        return degraded("governance_missing", "governance_missing")
    marker = index_lock.read_pending_marker(gov)
    if marker is not None:
        return degraded("pending_rebuild", "pending_rebuild")
    if not os.path.isfile(target):
        return degraded("missing", "missing")
    busy_ms = _remaining_busy_timeout_ms(deadline)
    try:
        conn = _connect_readonly(target, busy_ms)
    except _WalUncheckpointedError:
        return degraded("wal_uncheckpointed", "wal_uncheckpointed", busy_ms)
    except _ReadOnlyUnavailableError:
        return degraded("readonly_unavailable", "readonly_unavailable", busy_ms)
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return degraded("busy", "busy", busy_ms)
        return degraded("corrupt", "corrupt", busy_ms)
    except sqlite3.DatabaseError:
        return degraded("corrupt", "corrupt", busy_ms)
    try:
        state, detail, meta = _validate_read_index(conn, caps)
        if state == "schema_mismatch":
            return degraded("schema_mismatch", "schema_mismatch", busy_ms)
        if state == "capability_mismatch":
            return degraded(
                "capability_mismatch", "capability_mismatch", busy_ms)
        if state != "ok":
            return degraded("corrupt", "corrupt", busy_ms)
        added, changed, removed = _fingerprint_diff(conn, gov)
        if added or changed or removed:
            return degraded("stale", "stale", busy_ms)
        rows, mode, reason = _search_connection(conn, caps, query, limit)
        return _query_payload(
            query, "fresh", mode, reason, rows, limit, started, busy_ms, {
                "journal_mode": meta.get("journal_mode"),
                "sqlite_version": meta.get("sqlite_version"),
                "built_at": meta.get("built_at"),
                "capabilities": caps,
            })
    except sqlite3.OperationalError as exc:
        if _is_busy_error(exc):
            return degraded("busy", "busy", busy_ms)
        return degraded("corrupt", "corrupt", busy_ms)
    except sqlite3.DatabaseError:
        return degraded("corrupt", "corrupt", busy_ms)
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _add_common_arguments(parser):
    parser.add_argument("--project-root", default=".",
                        help="project root containing .governance/")
    parser.add_argument("--governance-dir", default=None,
                        help="explicit governance directory (overrides project root)")
    parser.add_argument("--index", default=None,
                        help="explicit index database path")
    parser.add_argument("--budget-ms", type=int, default=DEFAULT_BUDGET_MS,
                        help="entry budget in milliseconds (default 3000)")


def _build_cli_parser():
    parser = argparse.ArgumentParser(
        prog="governance_index.py",
        description="Read-only SQLite projection index for governance records")
    subparsers = parser.add_subparsers(dest="command")
    build_parser = subparsers.add_parser(
        "build", help="full rebuild (temp file, quick_check, atomic replace)")
    _add_common_arguments(build_parser)
    refresh_parser = subparsers.add_parser(
        "refresh", help="incremental refresh; corrupt index rebuilds")
    _add_common_arguments(refresh_parser)
    status_parser = subparsers.add_parser(
        "status", help="read-only index status and freshness check")
    _add_common_arguments(status_parser)
    query_parser = subparsers.add_parser(
        "query", help="read-only search with freshness and fallback handling")
    _add_common_arguments(query_parser)
    query_parser.add_argument("query", help="search text or record id")
    query_parser.add_argument("--limit", type=int, default=5)
    return parser


def _emit(payload):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None):
    parser = _build_cli_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    gov = resolve_governance_root(args.project_root, args.governance_dir)
    if args.command == "build":
        result = build_index(
            gov, args.index, budget_ms=args.budget_ms)
        _emit(result)
        return 0 if result.get("ok") else 1
    if args.command == "refresh":
        result = refresh_index(
            gov, args.index, budget_ms=args.budget_ms)
        _emit(result)
        return 0 if result.get("ok") else 1
    if args.command == "status":
        result = status_index(gov, args.index, budget_ms=args.budget_ms)
        _emit(result)
        return 0
    if args.command == "query":
        result = query_index(
            gov, args.query, args.index, limit=args.limit,
            budget_ms=args.budget_ms)
        _emit(result)
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
