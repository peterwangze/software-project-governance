#!/usr/bin/env python3
"""Restart-safe append-only event log for the executable Loop Engine.

FEAT-007 (ADR-014 §5.1, §5.2, 0.68.0). Product code, authorized by Design Review
APPROVED_WITH_NOTES/0 (EVD-841~843).

This module is the **restart-safe, multi-process-safe event log** for the 0.68.0
executable Loop Engine. Every PARO state mutation (FEAT-005
:func:`loop_paro_engine.apply_transition` / :func:`activate_unit`) and every
gate outcome (FEAT-006 :func:`loop_gate_processor.process_gate_result`) is
recorded here as one self-contained JSON line in
``HOST_ROOT/.governance/loop-event-log.jsonl`` (JSONL — one JSON object per
line, UTF-8, newline-terminated). The log is the replayable audit trail;
``flow-unit-runtime.json`` remains the operational truth (ADR-014 §3.4:
"two stores, one truth").

**Scope (FEAT-007):**

  - **Append-only writer** (:func:`append_event` / :func:`append_events`): open
    with ``"a"`` mode and write the full JSON line + ``\\n`` in ONE ``write()``
    call. This is the §5.2 atomic-line-append discipline — on POSIX writes
    smaller than ``PIPE_BUF`` (~4KB) are atomic; on Windows the temp-buffered
    single-write append is the robust pattern (Design Review P2-1 concern).
  - **Reader** (:func:`read_events` / :func:`last_event_for_unit`): parse the
    JSONL file, optionally filtered by ``unit_id``.
  - **Envelope validation** (:func:`validate_event`): the §5.1 required-fields
    check + the closed ``event_type`` enum (14 types).
  - **Monotonicity check** (:func:`check_cas_monotonicity`): for one unit's
    versioned commits sorted by timestamp, ``cas_version`` must be strictly monotonic +1
    (``from_version == previous cas_version``). Gaps/regressions = errors
    (§3.6).
  - **Phase-legality replay** (:func:`check_phase_legality`): replay the
    ``from_phase → to_phase`` transitions and verify each is legal per the §3.2
    table (delegates to :func:`loop_paro_engine.validate_transition`).

**Constraints honored (ADR-014 §9.2):**

  - This module is ADDITIVE. It does not modify FEAT-005/006 modules' behavior
    when the event log is absent (backward compat: ``log_path`` None or the
    file does not exist → appends are skipped gracefully via the callers'
    optional-event-log hook, and the readers here return empty).
  - The state-first/event-second ordering (§5.2 point 3) is enforced by the
    CALLERS (FEAT-005/006 append events AFTER the atomic state write commits);
    this module only provides the append primitive.
  - RISK-037 / RISK-042 remain open.

**Windows append safety (Design Review P2-1):** the atomicity concern is that
two concurrent processes appending to the same file could interleave bytes
within a line, producing a corrupt line. The remedy (§5.2 point 2) is:
open in ``"a"`` mode (which on both POSIX and Windows positions the file
offset at end-of-file for each write under the kernel's append discipline)
and write the FULL line + newline in ONE ``write()`` call. On POSIX this is
guaranteed atomic for writes < PIPE_BUF. On Windows, the C runtime's append
mode + single-write call is the documented robust pattern (the file system
append atomicity is per-write-call, not per-open-handle). The multi-process
threading test (:func:`tests.test_loop_event_log`) proves no lost/corrupt
events on this platform.

Usage:
    from loop_event_log import append_event, read_events, validate_event

    append_event({
        "event_id": "evt-...", "timestamp": "2026-07-23T14:05:11Z",
        "unit_id": "shitu.story.Skeleton", "event_type": "back_edge",
        "cas_version": 8, "from_version": 7,
        "from_phase": "reflect", "to_phase": "plan", "actor": "...",
    }, log_path=path_to_loop_event_log_jsonl)

    events = read_events(log_path=path_to_loop_event_log_jsonl,
                         unit_id="shitu.story.Skeleton")
"""

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path


# ═══════════════════════════════════════════════════════════════════════════
# Constants — event types (closed enum, ADR-014 §5.1) + required fields
# ═══════════════════════════════════════════════════════════════════════════

# The 14 event types of the closed enum (§5.1 table). validate_event rejects
# any event_type not in this set.
EVENT_TYPES = frozenset({
    "phase_enter",
    "phase_transition",
    "gate_result",
    "back_edge",
    "loop_exit",
    "fuse_trip",
    "escalation_resolved",
    "unit_blocked",
    "unit_withdrawn",
    "dependency_block",
    "wip_admit",
    "wip_deny",
    "phase_recovery",
    "recovery_conflict",
})

# The required top-level fields on every event envelope (§5.1). An event
# missing any of these is invalid (validate_event returns a per-field error).
REQUIRED_FIELDS = (
    "event_id",
    "timestamp",
    "unit_id",
    "event_type",
    "cas_version",
    "from_version",
    "from_phase",
    "to_phase",
    "actor",
)

# The default event-log filename (relative to a host root's .governance/).
EVENT_LOG_FILENAME = "loop-event-log.jsonl"
EVENT_LOG_DIRNAME = ".governance"


# ═══════════════════════════════════════════════════════════════════════════
# Path resolution
# ═══════════════════════════════════════════════════════════════════════════


def default_log_path(root=None):
    """Return the default ``loop-event-log.jsonl`` path for a host ``root``.

    When ``root`` is None, returns the conventional path relative to the
    current working directory (``./.governance/loop-event-log.jsonl``). When
    ``root`` is given, returns ``<root>/.governance/loop-event-log.jsonl``
    (the RISK-040 HOST_PROJECT_ROOT location). Never raises.
    """
    if root is None:
        base = Path.cwd()
    else:
        base = Path(root)
    return base / EVENT_LOG_DIRNAME / EVENT_LOG_FILENAME


def _resolve_path(log_path):
    """Normalize ``log_path`` to a Path (or None → default under cwd)."""
    if log_path is None:
        return default_log_path(None)
    return Path(log_path) if not isinstance(log_path, Path) else log_path


# Per-file append lock. The atomic line append relies on the kernel's append
# discipline (POSIX) / the C runtime's append mode (Windows), so the lock is
# NOT load-bearing for cross-PROCESS safety — it only prevents same-process
# threads from interleaving their Python-level write() preparations. The
# multi-process test proves the file-level append is safe WITHOUT this lock;
# it is belt-and-suspenders for the in-process case (and for Windows, where
# the C runtime's append atomicity is per-write-call).
_APPEND_LOCKS = {}
_APPEND_LOCKS_GUARD = threading.Lock()


def _append_lock(path_str):
    """Return (creating if necessary) the threading.Lock for an append path."""
    with _APPEND_LOCKS_GUARD:
        lock = _APPEND_LOCKS.get(path_str)
        if lock is None:
            lock = threading.Lock()
            _APPEND_LOCKS[path_str] = lock
        return lock


# ═══════════════════════════════════════════════════════════════════════════
# Event envelope construction helpers
# ═══════════════════════════════════════════════════════════════════════════


def new_event_id():
    """Return a fresh unique event id (uuid4 hex, 32 chars).

    Per §5.1 the event_id is "ULID or uuid4 hex — unique, monotonic-ish for
    ordering". We use uuid4 hex (stdlib only; ULID would need a dependency).
    Uniqueness, not monotonicity, is the load-bearing property — ordering is
    recovered from the on-disk line order (append-only) and from the
    timestamp + cas_version.
    """
    return uuid.uuid4().hex


def now_timestamp():
    """Return the current UTC time as an ISO-8601 string with ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_event(unit_id, event_type, *, cas_version, from_version, actor,
                from_phase=None, to_phase=None, gate_id=None, tier=None,
                evidence_ref=None, payload=None, event_id=None, timestamp=None,
                reason=None):
    """Build a complete, valid event envelope (§5.1) with generated defaults.

    This is the convenience constructor the FEAT-005/006 wiring uses: it fills
    ``event_id`` (uuid4 hex) and ``timestamp`` (ISO-8601 UTC) when absent, and
    always includes every required field. ``payload`` is merged into the
    envelope top-level under the ``"payload"`` key (event-specific facts).

    Returns the event dict. Does NOT append it — call :func:`append_event`.
    """
    ev = {
        "event_id": event_id if event_id else new_event_id(),
        "timestamp": timestamp if timestamp else now_timestamp(),
        "unit_id": unit_id,
        "event_type": event_type,
        "cas_version": cas_version,
        "from_version": from_version,
        "from_phase": from_phase,
        "to_phase": to_phase,
        "actor": actor,
        "gate_id": gate_id,
        "tier": tier,
        "evidence_ref": evidence_ref,
        "payload": payload if isinstance(payload, dict) else {},
    }
    if reason is not None:
        ev["reason"] = reason
    return ev


# ═══════════════════════════════════════════════════════════════════════════
# Append-only JSONL writer (ADR-014 §5.2)
# ═══════════════════════════════════════════════════════════════════════════


def append_event(event, *, log_path=None):
    """Append one event dict as a single JSON line to the event log.

    Atomic line append (§5.2 point 2). Two layers of safety:

      1. **Cross-process file lock** (the Design Review P2-1 concern): a
         companion ``<logfile>.lock`` file is acquired exclusively for the
         duration of the open-write-close. On POSIX this is ``fcntl.flock``;
         on Windows it is ``msvcrt.locking`` on byte 0. This is what makes
         two genuinely-separate processes (separate interpreters, separate
         file handles) serialize their appends — the in-process threading
         lock alone cannot do this.
      2. **Single ``write()`` call** in ``"a"`` mode: even if the lock were
         absent, writing the full line + ``"\\n"`` in one call is atomic at
         the line level on POSIX (writes < PIPE_BUF) and is the documented
         robust Windows pattern.

    Each event line is self-contained and carries both ``from_version`` and
    ``cas_version``, so even if two events interleave in arrival order, each is
    independently interpretable and the monotonicity check detects any
    out-of-order regression.

    The event is JSON-serialized with ``ensure_ascii=False`` (UTF-8 native).
    The file is created (with parents) if absent. Never raises on success;
    on an unrecoverable I/O error the exception propagates to the caller
    (the FEAT-005/006 callers treat the event append as best-effort AFTER the
    state write has committed, so a lost event is recoverable on restart via
    the §3.5 state-ahead-of-log → phase_recovery path).

    Args:
        event: the event dict to append. If it lacks ``event_id`` or
            ``timestamp`` they are generated. If it is not a dict, the call is
            a no-op (defensive — the caller's success path already produced a
            dict).
        log_path: path to the JSONL log file. None → default under cwd.
    """
    if not isinstance(event, dict):
        return
    # Fill the generated defaults if the caller did not supply them (the
    # FEAT-005/006 wiring stamps cas_version/from_version but leaves
    # event_id/timestamp to this module).
    if not event.get("event_id"):
        event["event_id"] = new_event_id()
    if not event.get("timestamp"):
        event["timestamp"] = now_timestamp()

    line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"

    path = _resolve_path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path_str = str(path.resolve() if path.exists() else path)
    thread_lock = _append_lock(path_str)
    with thread_lock:
        # Cross-process mutual exclusion via a companion lock file. This is
        # the load-bearing safety for the multi-process append test (two
        # separate interpreters racing). The thread lock above only serializes
        # same-process threads; the file lock serializes separate processes.
        with _cross_process_lock(path, best_effort=True):
            # "a" mode: O_APPEND on POSIX; the Windows C runtime also honors
            # append mode (each write goes to end-of-file). One write() call
            # for the whole line + newline = atomic at the line level.
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)


def _cross_process_lock(path, *, best_effort=False):
    """Return a context manager acquiring an exclusive cross-process lock.

    Guards a companion ``<path>.lock`` file. On POSIX uses ``fcntl.flock``
    (LOCK_EX); on Windows uses ``msvcrt.locking`` on byte 0 (LK_LOCK, blocking
    with retry). The lock file is created if absent. The lock is released on
    context exit (the lock file is left in place — it is reused for the life
    of the log; this avoids a create/delete race). Never blocks forever: the
    Windows path retries ``LK_NBLCK`` with a bounded backoff and raises on
    timeout. Only an append-only event writer opts into the unlocked fallback.
    """
    import contextlib

    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        import msvcrt

        @contextlib.contextmanager
        def _win_lock():
            fd = _acquire_win_lock(lock_path, best_effort=best_effort)
            try:
                yield
            finally:
                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass

        return _win_lock()

    # POSIX.
    try:
        import fcntl
    except ImportError:  # pragma: no cover - POSIX always has fcntl
        if not best_effort:
            raise OSError("exclusive process locks are unavailable")
        import contextlib

        @contextlib.contextmanager
        def _noop_lock():
            yield

        return _noop_lock()

    @contextlib.contextmanager
    def _posix_lock():
        fh = open(lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()

    return _posix_lock()


def _acquire_win_lock(lock_path, *, attempts=40, base_delay=0.005, best_effort=False):
    """Open + exclusively lock ``lock_path`` byte 0 on Windows (blocking-retry).

    Returns the raw file descriptor (the caller unlocks + closes it). Uses
    ``msvcrt.locking`` with ``LK_NBLCK`` (non-blocking) + bounded retry/backoff
    so two processes serialize. An append-only caller can explicitly allow an
    unlocked fd on timeout; state writers must acquire the lock.
    """
    import msvcrt
    import time
    # Open R+W so locking is allowed; create if absent.
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    for attempt in range(attempts):
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return fd
        except OSError as exc:
            if attempt == attempts - 1:
                if best_effort:
                    return fd
                os.close(fd)
                raise TimeoutError(f"timed out acquiring state lock: {lock_path}") from exc
            time.sleep(base_delay * (1.4 ** min(attempt, 10)))
    return fd


def append_events(events, *, log_path=None):
    """Append multiple events to the log, in order (one line each).

    Calls :func:`append_event` for each event in ``events`` (preserving order).
    A non-list/empty ``events`` is a no-op. Each event is appended as a
    separate atomic line append (not one giant write) so a partial failure
    leaves a prefix of the events committed, not a corrupt multi-event line.
    """
    if not isinstance(events, (list, tuple)):
        return
    for event in events:
        append_event(event, log_path=log_path)


# ═══════════════════════════════════════════════════════════════════════════
# JSONL reader
# ═══════════════════════════════════════════════════════════════════════════


def read_events(*, log_path=None, unit_id=None):
    """Read all events from the JSONL log, optionally filtered by ``unit_id``.

    Parses one JSON object per non-blank line. Malformed lines are SKIPPED
    (the log is append-only and a torn write would manifest as a malformed
    final line; skipping it is the fail-safe read — the consistency check
    :func:`check_cas_monotonicity` will then flag the gap). Lines are returned
    in on-disk order (append order = wall-clock order, modulo concurrent
    append interleaving which the monotonicity check detects).

    Args:
        log_path: path to the JSONL log file. None → default under cwd.
        unit_id: when given, only events whose ``unit_id`` matches are
            returned. None (default) returns all events.

    Returns:
        list[dict]: the parsed events, in on-disk order. Empty list when the
        file is missing/empty or contains no parseable lines. Never raises.
    """
    path = _resolve_path(log_path)
    try:
        return _read_event_file(path, unit_id=unit_id)
    except (OSError, UnicodeDecodeError):
        return []


def _read_event_file(path, *, unit_id=None, errors=None):
    if not path.is_file():
        return []
    # The public reader retains its tolerant text-splitting contract. Strict
    # readers identify physical JSONL lines, including undecodable bytes.
    lines = (path.read_text(encoding="utf-8").splitlines() if errors is None
             else path.read_bytes().split(b"\n"))
    events = []
    for lineno, line in enumerate(lines, 1):
        if isinstance(line, bytes):
            try:
                line = line.decode("utf-8")
            except UnicodeDecodeError as exc:
                errors.append(f"cannot read event log {path}: line {lineno}: {exc}")
                continue
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as exc:
            if errors is not None:
                errors.append(f"{path}: line {lineno}: invalid JSON: {exc.msg}")
            continue
        if not isinstance(ev, dict):
            if errors is not None:
                errors.append(f"{path}: line {lineno}: event must be an object")
            continue
        if unit_id is not None and ev.get("unit_id") != unit_id:
            continue
        events.append(ev)
    return events


def last_event_for_unit(unit_id, *, log_path=None):
    """Return the last event for ``unit_id`` (None if none / file missing).

    "Last" = the final event for this unit in on-disk (append) order. Used by
    the restart consistency check (§3.5): the on-disk ``cas_version`` should
    equal the last logged event's ``cas_version``. Never raises.
    """
    events = read_events(log_path=log_path, unit_id=unit_id)
    return events[-1] if events else None


# ═══════════════════════════════════════════════════════════════════════════
# Event envelope validation (ADR-014 §5.1)
# ═══════════════════════════════════════════════════════════════════════════


def validate_event(event):
    """Validate one event envelope (§5.1). Returns a list of error strings.

    Empty list = valid. Checks:

      - ``event`` is a dict.
      - Every name in :data:`REQUIRED_FIELDS` is present.
      - ``event_type`` is in the closed enum :data:`EVENT_TYPES`.
      - ``cas_version`` and ``from_version`` are ints (not bool) when present.

    This is the per-event structural check; cross-event invariants
    (monotonicity, phase legality) are :func:`check_cas_monotonicity` and
    :func:`check_phase_legality`. Never raises.
    """
    errors = []
    if not isinstance(event, dict):
        return ["event is not a dict (got {0})".format(type(event).__name__)]
    for field in REQUIRED_FIELDS:
        if field not in event:
            errors.append("missing required field {0!r}".format(field))
    event_type = event.get("event_type")
    if isinstance(event_type, str) and event_type not in EVENT_TYPES:
        errors.append(
            "unknown event_type {0!r} (not in the closed enum of {1} types)"
            .format(event_type, len(EVENT_TYPES))
        )
    # cas_version / from_version must be ints (not bool) when present.
    for vfield in ("cas_version", "from_version"):
        v = event.get(vfield)
        if v is not None and not (isinstance(v, int) and not isinstance(v, bool)):
            errors.append(
                "{0!r} must be an integer (not bool) when present (got {1!r})"
                .format(vfield, v)
            )
    return errors


# ═══════════════════════════════════════════════════════════════════════════
# Monotonicity check (ADR-014 §3.6)
# ═══════════════════════════════════════════════════════════════════════════


def _events_in_order(indexed_events):
    """Preserve timestamp and CAS tie-breaking for legacy public replay."""
    def key(row):
        _, ev = row
        ts = ev.get("timestamp")
        ts = ts if isinstance(ts, str) else ""
        cv = ev.get("cas_version")
        cv = cv if isinstance(cv, int) and not isinstance(cv, bool) else -1
        return (ts, cv)
    return sorted(indexed_events, key=key)


_ADMISSION_EVENTS = frozenset(("wip_admit", "wip_deny", "dependency_block"))
_GATE_OUTCOMES = frozenset(("loop_exit", "back_edge", "fuse_trip", "unit_blocked"))
_RECOVERY_EVENTS = frozenset(("phase_recovery", "recovery_conflict"))
# The original recovery hook accepts unit/version observations, optionally
# describing a phase transition. Only this projection may omit its predecessor.
_REDUCED_RECOVERY_FIELDS = frozenset(("unit_id", "cas_version", "event_type", "from_phase", "to_phase"))


def _event_label(index, event):
    return "event #{} ({} {})".format(index, event.get("event_type", "phase"), event.get("event_id", ""))


def _admission_issues(event):
    issues = validate_event(event)
    for key in ("unit_id", "event_id", "timestamp", "actor"):
        if not isinstance(event.get(key), str) or not event[key].strip():
            issues.append(f"admission event requires a nonempty {key}")
    payload = event.get("payload")
    for key in ("cas_version", "from_version", "from_phase", "to_phase"):
        if event.get(key) is not None or (isinstance(payload, dict) and payload.get(key) is not None):
            issues.append(f"admission {key} must be empty")
    return issues


def _valid_commit_predecessor(version, source):
    if version == 0:
        return source is None or (type(source) is int and source == 0)
    return type(source) is int and source == version - 1


def recovery_log_versions(events, issues):
    """Read the highest committed CAS and the versions observed by prior recovery."""
    highest, recovered, conflicts = None, set(), set()
    for index, event in enumerate(events, 1):
        kind, version = event.get("event_type"), event.get("cas_version")
        label = _event_label(index, event)
        if kind is not None and not isinstance(kind, str):
            issues.append(f"{label}: invalid event_type")
            continue
        if kind in _ADMISSION_EVENTS:
            issues.extend(f"{label}: {msg}" for msg in _admission_issues(event))
            continue
        if type(version) is not int or version < 0:
            issues.append(f"{label}: invalid cas_version {version!r}")
            continue
        if kind in _RECOVERY_EVENTS:
            data = event.get("payload")
            if not isinstance(data, dict):
                issues.append(f"{label}: invalid recovery observation")
            elif kind == "phase_recovery":
                observed = data.get("recovered_version")
                if type(observed) is int and observed == version:
                    recovered.add(version)
                else:
                    issues.append(f"{label}: inconsistent recovery observation")
            elif type(data.get("on_disk_version")) is int and data["on_disk_version"] == version:
                ahead = data.get("last_logged_version")
                if type(ahead) is int:
                    conflicts.add((version, ahead))
            else:
                issues.append(f"{label}: inconsistent recovery observation")
            continue
        if (kind not in (None, "phase_enter", "phase_transition", "gate_result", "unit_withdrawn")
                and kind not in _GATE_OUTCOMES):
            issues.append(f"{label}: not a PARO commit")
            continue
        source = event.get("from_version")
        reduced_phase = (kind in (None, "phase_enter", "phase_transition")
                         and event.keys() <= _REDUCED_RECOVERY_FIELDS)
        if not reduced_phase and not _valid_commit_predecessor(version, source):
            issues.append(f"{label}: unit {event.get('unit_id')!r}: invalid from_version "
                          f"{source!r} for cas_version {version}")
            continue
        highest = version if highest is None else max(version, highest)
    return highest, recovered, conflicts


def _replay_groups(events, errors, unit_id, *, complete):
    """Keep physical events available for audit, grouping only views of the same CAS write."""
    from itertools import groupby

    commits = []
    for index, ev in enumerate(events, 1):
        kind = ev.get("event_type")
        label = _event_label(index, ev)
        if "event_type" in ev and (not isinstance(kind, str) or not kind):
            errors.append(f"{label}: event_type must be a nonempty string")
            continue
        if "unit_id" in ev and ev.get("unit_id") != unit_id:
            errors.append(f"{label}: unit_id differs from {unit_id!r}")
        if kind in _ADMISSION_EVENTS:
            errors.extend(f"{label}: {msg}" for msg in _admission_issues(ev))
        elif kind not in _RECOVERY_EVENTS:
            commits.append((index, ev))
    # Every native writer commits state before appending its journal entry.
    # Stable CAS order preserves the physical order of a gate's paired views.
    if any("event_id" in ev or ev.get("event_type") == "gate_result" for _, ev in commits):
        commits.sort(key=lambda row: row[1]["cas_version"] if type(row[1].get("cas_version")) is int else -1)
    elif not complete:
        commits = _events_in_order(commits)
    for _, items in groupby(commits, key=lambda row: row[1].get("cas_version")):
        group = list(items)
        if len(group) > 1:
            first = group[0][1]
            second = group[1][1]
            label = _event_label(*group[1])
            if (len(group) != 2 or first.get("event_type") != "gate_result"
                    or second.get("event_type") not in _GATE_OUTCOMES):
                errors.append(f"{label}: repeated cas_version outside one gate commit")
                yield group[:1]
                continue
            for key in ("unit_id", "gate_id", "tier", "cas_version", "from_version", "evidence_ref"):
                if first.get(key) != second.get(key) or type(first.get(key)) is not type(second.get(key)):
                    errors.append(f"{label}: gate commit has conflicting {key}")
        yield group


def _version_errors(event, previous, *, complete):
    cv, fv = event.get("cas_version"), event.get("from_version")
    errors = []
    if type(cv) is not int or cv < 0:
        return ["cas_version must be a non-negative integer (got {!r})".format(cv)]
    if previous is None:
        if complete and cv != 0:
            errors.append(f"first event cas_version must be 0 (activation), got {cv}")
        if not _valid_commit_predecessor(cv, fv):
            if cv == 0:
                errors.append("activation from_version must be empty or zero")
            elif event.get("event_type") in EVENT_TYPES:
                errors.append("from_version must precede the committed cas_version")
    else:
        # Compact, pre-envelope runtime histories carried only their destination version.
        if "from_version" in event or not complete or "event_type" in event:
            if type(fv) is not int or fv != previous:
                errors.append(f"from_version ({fv}) != previous cas_version ({previous})")
        if cv != previous + 1:
            errors.append(f"cas_version ({cv}) is not previous+1 ({previous}+1) — not monotonic")
    return errors


def _forward_gate_options(registry, tier, gate_id, unit):
    paths = [registry["iteration_paths"].get(tier, [])]
    if tier == "middle":
        choices = registry["middle_delivery_paths"]
        if unit:
            release = unit.get("release_version") or unit.get("entry_gate") == "G8"
            paths = [choices["release" if release else "delivery"]]
        else:
            paths = choices.values()
    return {(tier, following) for path in paths for current, following in zip(path, path[1:])
            if current == gate_id}


def _gate_destination(receipt, outcome, previous_phase, frames, *, unit, plugin_home):
    """Recover the phase move from the gate writer's result and companion record."""
    import loop_engine
    import loop_gate_processor as gate
    import loop_paro_engine as paro

    gate_id = receipt.get("gate_id")
    data = receipt.get("payload")
    if not isinstance(data, dict) or not isinstance(data.get("result"), str) or not data["result"].strip():
        return None, "gate result evidence is missing"
    status = gate._map_result(data["result"])
    if status != data.get("mapped_status"):
        return None, "gate result contradicts mapped_status"
    registry, problems = loop_engine.load_loop_registry(plugin_home)
    if problems:
        return None, "; ".join(problems)
    rule = loop_engine._entry_by_id(registry.get("loop_gate_semantics"), "gate_id", gate_id)
    tier = receipt.get("tier")
    if (not rule or not isinstance(tier, str)
            or gate_id not in registry["iteration_paths"].get(tier, [])
            and gate_id not in registry["optional_entry_gates"].get(tier, [])):
        return None, "gate or tier is inconsistent with registered gate semantics"
    on_fail = rule.get("on_fail")
    next_gate, next_tier = data.get("next_gate"), data.get("next_tier")
    continuation = "next_gate" in data or "next_tier" in data
    kind = outcome.get("event_type") if outcome else None
    details = outcome.get("payload") if outcome else {}
    if not isinstance(details, dict):
        return None, "gate outcome payload must be an object"
    if previous_phase != paro.REFLECT and not (
        kind == "unit_blocked" and status in ("failed", "blocked")
        and previous_phase in (paro.PLAN, paro.ACT, paro.OBSERVE)
    ):
        return None, "illegal phase transition: gate requires reflect"
    if status == "passed":
        options = {frames[-1]} if frames else _forward_gate_options(registry, tier, gate_id, unit)
        if continuation:
            if kind is not None or not isinstance(next_gate, str) or not isinstance(next_tier, str):
                return None, "invalid passed gate continuation"
            if (next_tier, next_gate) not in options:
                return None, "gate continuation is not the registered next gate or return frame"
            if frames:
                frames.pop()
            target = paro.PLAN
        elif kind == "loop_exit":
            if options:
                return None, "gate exit has an outstanding continuation"
            target = paro.EXIT
        else:
            return None, "passed gate requires exit or continuation evidence"
    elif kind == "unit_blocked" and not continuation and (status == "blocked" or on_fail == "escalate-directly"):
        target = "blocked"
    elif status == "failed" and kind in ("back_edge", "fuse_trip") and on_fail != "escalate-directly":
        if kind == "fuse_trip":
            target = paro.ESCALATE
            facts = details
        else:
            target = paro.PLAN
            if details.get("from_phase") != previous_phase or details.get("to_phase") != target:
                return None, "gate back_edge payload has missing or contradictory phase evidence"
            count = details.get("new_loop_count")
            if type(count) is not int or count < 1:
                return None, "back_edge requires a positive new_loop_count"
            loop_state = gate._loop_state_of(unit) if unit else {}
            limit = gate._fuse_max_rounds(unit) if unit and loop_state.get("active_loop_tier") == tier else None
            if limit is None:
                limit = registry["loop_fuses"].get(rule.get("fuse_ref"), {}).get("max_rounds")
            facts = {"loop_count": count - 1, "max_rounds": limit}
        legal, reason = paro.validate_transition(previous_phase, target, dict(facts, gate_result=data["result"]))
        if not legal:
            return None, f"illegal phase transition: {reason}"
        route = registry["rework_targets"].get(gate_id) if kind == "back_edge" else None
        if (next_tier, next_gate) != (tuple(route) if route else (None, None)) or continuation != bool(route):
            return None, "gate rework continuation does not match its registered target"
        if route:
            frames.append((tier, gate_id))
    else:
        return None, "gate result and outcome are inconsistent or missing"
    # The gate writer records back-edge phases inside payload; other outcomes
    # may have only the result and companion kind. Cross-check every recorded phase.
    for row in (receipt, outcome):
        if not row:
            continue
        payload = row["payload"]
        for field, expected in (("from_phase", previous_phase), ("to_phase", target)):
            for observed in (row.get(field), payload.get(field)):
                if observed is not None and observed != expected:
                    return None, f"gate {field} {observed!r} contradicts {expected!r}"
    return target, None


def _phase_destination(group, previous, frames, *, unit, plugin_home, complete):
    import loop_paro_engine as paro

    event = group[0][1]
    kind = event.get("event_type")
    if kind == "gate_result":
        pending_frames = frames.copy()
        target, issue = _gate_destination(event, group[1][1] if len(group) == 2 else None, previous,
                                          pending_frames, unit=unit, plugin_home=plugin_home)
        if issue is None:
            frames[:] = pending_frames
        return target, issue
    if kind not in (None, "phase_enter", "phase_transition", "back_edge", "loop_exit", "fuse_trip", "unit_withdrawn"):
        if complete:
            return None, f"no phase transition is established for {kind!r}"
        return previous, None
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    source = event.get("from_phase")
    target = event.get("to_phase")
    if kind == "phase_transition" and source is None:
        return None, "illegal phase transition: phase_transition has no from_phase"
    if kind == "phase_enter" and previous in ("blocked", paro.ESCALATE):
        # loop resume stores the resolution's evidence pointer in the phase_enter.
        if not event.get("evidence_ref") or payload.get("evidence") != event["evidence_ref"]:
            return None, "phase_enter after a blocked gate requires resolution evidence"
        previous = None
    elif kind == "phase_enter" and previous == paro.EXIT:
        if event.get("actor") != "contract-recheck" or not event.get("evidence_ref"):
            return None, "phase_enter after a completed gate requires contract recheck evidence"
        previous = None
    if source is not None and not (previous is None and not complete):
        normalized = paro._normalize_from_phase(source)
        if normalized != previous:
            return None, f"illegal phase transition: from_phase {source!r} differs from cursor {previous!r}"
    facts = dict(payload)
    for key in ("gate_result", "loop_count", "max_rounds"):
        if event.get(key) is not None:
            facts[key] = event[key]
    if kind in ("loop_exit", "fuse_trip", "back_edge") and facts.get("gate_result") is None:
        return None, f"insufficient gate verdict evidence for unpaired {kind}"
    source = source if source is not None else previous
    if not isinstance(target, str) or (source is not None and not isinstance(source, str)):
        return None, "illegal phase transition: expected a source phase and a target phase name"
    legal, reason = paro.validate_transition(source, target, facts)
    if not legal:
        return None, f"illegal phase transition {source!r}→{target!r}: {reason}"
    expected = {"phase_enter": "phase_enter", "back_edge": "back_edge+gate_result",
                "loop_exit": "gate_result+loop_exit", "fuse_trip": "fuse_trip+gate_result",
                "unit_withdrawn": "unit_withdrawn"}
    if kind in expected and reason != expected[kind]:
        return None, f"{kind} is inconsistent with phase transition {source!r}→{target!r}"
    if kind == "phase_transition" and reason not in ("phase_transition", "phase_transition+gate_result"):
        return None, f"phase_transition is inconsistent with {reason}"
    return target, None


def _replay_unit_events(events, *, versions, phases, complete=False, unit=None, plugin_home=None):
    if not isinstance(events, (list, tuple)):
        return ["events_for_unit must be a list"]
    events = [event for event in events if isinstance(event, dict)]
    unit_id = unit.get("flow_unit_id") if unit else next(
        (event["unit_id"] for event in events if "unit_id" in event), None)
    previous_cas, previous_phase, expected_gate = None, None, None
    has_activation = False
    frames, errors = [], []
    for group in _replay_groups(events, errors, unit_id, complete=complete):
        index, event = group[0]
        label = _event_label(index, event)
        before = len(errors)
        if versions:
            if complete and previous_cas is None and "event_type" in event and event["event_type"] != "phase_enter":
                errors.append(f"{label}: native phase history must begin with activation")
            errors.extend(f"{label}: {issue}" for issue in _version_errors(event, previous_cas, complete=complete))
            if type(event.get("cas_version")) is int:
                previous_cas = event["cas_version"]
        if phases:
            kind = event.get("event_type")
            if kind == "gate_result" and expected_gate:
                observed = (event.get("tier"), event.get("gate_id"))
                if any(wanted is not None and actual != wanted
                       for wanted, actual in zip(expected_gate, observed)):
                    errors.append(f"{label}: expected gate {expected_gate!r}, got {observed!r}")
            target, issue = _phase_destination(group, previous_phase, frames, unit=unit,
                                               plugin_home=plugin_home, complete=complete)
            if issue:
                errors.append(f"{label}: {issue}")
            else:
                previous_phase = target
                if event.get("cas_version") == 0 and target == "plan" and kind in (None, "phase_enter"):
                    registered = (unit.get("entry_tier"), unit.get("entry_gate")) if unit else (None, None)
                    recorded = (event.get("tier"), event.get("gate_id"))
                    if any(a is not None and b is not None and a != b for a, b in zip(registered, recorded)):
                        errors.append(f"{label}: expected gate {registered!r} at activation, got {recorded!r}")
                    expected_gate = tuple(a if a is not None else b for a, b in zip(registered, recorded))
                    has_activation = len(errors) == before
                elif kind == "gate_result":
                    data = event["payload"]
                    if "next_gate" in data:
                        expected_gate = (data["next_tier"], data["next_gate"])
                    else:
                        # Local iteration, resolution and contract recheck all
                        # preserve the gate at which the previous attempt ended.
                        expected_gate = (event.get("tier"), event.get("gate_id"))
    if complete and unit is None and not has_activation:
        for index, event in enumerate(events, 1):
            kind = event.get("event_type")
            if isinstance(kind, str) and kind in _ADMISSION_EVENTS:
                errors.append(f"{_event_label(index, event)}: admission unit is absent from the runtime")
                break
    return errors


def check_cas_monotonicity(events_for_unit):
    """Check +1 per commit, allowing closure and partial sequences to begin above zero."""
    return _replay_unit_events(events_for_unit, versions=True, phases=False)


def check_phase_legality(events_for_unit):
    """Check PARO transitions, including the multiple records of a single gate commit."""
    return _replay_unit_events(events_for_unit, versions=False, phases=True)


def check_native_history(events, *, unit=None, plugin_home=None):
    """Validate a unit's complete CAS history, including admission ownership."""
    return _replay_unit_events(events, versions=True, phases=True, complete=True,
                               unit=unit, plugin_home=plugin_home)


# ═══════════════════════════════════════════════════════════════════════════
# Restart recovery commit (ADR-014 §3.5) — write synthetic events to the log
# ═══════════════════════════════════════════════════════════════════════════


def commit_recovery(recovery_result, *, log_path=None, actor="recover_state"):
    """Write a :class:`loop_paro_engine.RecoveryResult`'s synthetic events to the log.

    FEAT-007 completes the §3.5 restart-recovery path: ``recover_state`` is a
    PURE READ that classifies each active unit's on-disk-vs-log consistency and
    collects (a) ``phase_recovery`` synthetic events for state-ahead-of-log
    units and (b) ``recovery_conflict`` markers for log-ahead-of-state units.
    This function commits those markers to the event log so the audit trail is
    consistent after restart (the gap between state and log is closed on the
    log side; the fail-closed units get a recovery_conflict event).

    Args:
        recovery_result: a :class:`loop_paro_engine.RecoveryResult` (the
            return value of :func:`loop_paro_engine.recover_state`). For
            tolerance, any object with ``synthetic_events`` and ``conflicts``
            attributes (or a dict with those keys) is accepted.
        log_path: path to the JSONL log file. None → default under cwd.
        actor: the actor string for the recorded events.

    Returns:
        int: the number of events appended (synthetic phase_recovery events +
        recovery_conflict markers). Never raises — best-effort.
    """
    synth = []
    conflicts = []
    units = {}
    if hasattr(recovery_result, "synthetic_events"):
        synth = list(getattr(recovery_result, "synthetic_events") or [])
        conflicts = list(getattr(recovery_result, "conflicts") or [])
        units = getattr(recovery_result, "units", {}) or {}
    elif isinstance(recovery_result, dict):
        synth = list(recovery_result.get("synthetic_events") or [])
        conflicts = list(recovery_result.get("conflicts") or [])
        units = recovery_result.get("units") or {}

    count = 0
    for ev in synth:
        # Build a full §5.1 envelope around the synthetic event.
        unit_id = ev.get("unit_id") if isinstance(ev, dict) else None
        full = build_event(
            unit_id, "phase_recovery",
            cas_version=ev.get("cas_version") if isinstance(ev, dict) else None,
            from_version=None,
            actor=actor,
            from_phase=None,
            to_phase=None,
            payload={"recovered_version": ev.get("cas_version") if isinstance(ev, dict) else None,
                     "reason": ev.get("reason") if isinstance(ev, dict) else None},
        )
        append_event(full, log_path=log_path)
        count += 1

    for uid in conflicts:
        state = units.get(uid, {}) if isinstance(units, dict) else {}
        if state.get("recovery_conflict_recorded"):
            continue
        full = build_event(
            uid, "recovery_conflict",
            cas_version=state.get("cas_version") if isinstance(state, dict) else None,
            from_version=None,
            actor=actor,
            from_phase=None,
            to_phase=None,
            payload={
                "last_logged_version": state.get("last_logged_version"),
                "on_disk_version": state.get("cas_version") if isinstance(state, dict) else None,
                "reason": "event log ahead of on-disk state; unit fail-closed to blocked",
            },
        )
        append_event(full, log_path=log_path)
        count += 1

    return count


__all__ = [
    "EVENT_TYPES",
    "REQUIRED_FIELDS",
    "EVENT_LOG_FILENAME",
    "EVENT_LOG_DIRNAME",
    "default_log_path",
    "new_event_id",
    "now_timestamp",
    "build_event",
    "append_event",
    "append_events",
    "read_events",
    "last_event_for_unit",
    "validate_event",
    "check_cas_monotonicity",
    "check_phase_legality",
    "check_native_history",
    "commit_recovery",
]


if __name__ == "__main__":  # pragma: no cover - manual smoke
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ev = build_event(
        "smoke.unit", "phase_transition", cas_version=1, from_version=0,
        actor="smoke", from_phase="plan", to_phase="act",
    )
    errs = validate_event(ev)
    print("built event; validation errors: {0}".format(errs or "none"))
    print("monotonicity of [v0, v1]: {0}".format(
        check_cas_monotonicity([
            {"timestamp": "2026-07-23T00:00:00Z", "cas_version": 0,
             "from_version": None, "to_phase": "plan"},
            {"timestamp": "2026-07-23T00:00:01Z", "cas_version": 1,
             "from_version": 0, "from_phase": "plan", "to_phase": "act"},
        ])
    ))
