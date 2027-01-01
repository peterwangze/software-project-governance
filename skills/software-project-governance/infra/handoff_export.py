"""Read-only handoff export package — FEAT-155 (0.105.0 D13).

Design anchors (docs/architecture/governance-records-evolution-design.md):

* §4.5: a read-only command exports active units, root contracts, pending
  decisions and recent decisions.  Every record carries a §4.2 reference unit
  (numbered id + line-text SHA-256; unnumbered path + line-text SHA-256);
  whole-file SHA-256 is used ONLY for immutable objects (attached external
  evidence bodies, review report originals) and the package's own digest.
  The package is a handoff artifact — not a backup and not authoritative —
  and is never committed to Git.
* §4.2: line-text SHA-256 is the SHA-256 of the referenced physical line
  without its trailing newline, newlines normalized to LF, UTF-8 encoded.
  Numbered references are keyed by id and resolved across hot + archive
  (append changes line numbers and archive moves change paths, never ids or
  line text); unnumbered references are keyed by path + line fingerprint
  (indexed ledger rows are searched by fingerprint across hot + archive;
  unindexed files are located by path first).
* §7.4 / D3: the active-unit definition is consumed from the shared
  ``governance_progress.active_unit_entries`` projection (definition string
  from ``bootstrap_compact_index``), never re-implemented here.
* §10.1 D13: includes active units, root contracts, pending decisions, recent
  decisions and the checksum list; references still validate after ledger
  appends and archive relocation; zero writes to the source directory.

Read-only boundary: stdlib-only at import time; heavy governance helpers are
imported function-locally; no writes anywhere under ``.governance/`` (no
index build/refresh, no lock files, no receipts, no subprocesses).  The
explicit ``--output PATH`` write target must stay outside ``.governance/``;
the default output is stdout and writes nothing.

Usage:
    python <plugin_home>/infra/verify_workflow.py handoff-export \\
        [--output PATH] [--recent-decisions N] [--format json|text]
    python <plugin_home>/infra/verify_workflow.py handoff-export \\
        --verify PACKAGE [--format json|text]
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

PACKAGE_SCHEMA = "governance-handoff/1"
VERIFY_SCHEMA = "governance-handoff-verify/1"
CHECKSUMS_SCHEMA = "handoff-checksums/1"
WRITE_SCHEMA = "governance-handoff-write/1"

DEFAULT_RECENT_DECISIONS = 10
MAX_RECENT_DECISIONS = 1000

AUTHORITY_CALIBER = (
    "handoff-only: this export is a handoff artifact, not a backup and not "
    "authoritative; the governance ledgers remain the authority"
)
REFERENCE_CALIBER = (
    "design §4.2 reference unit: numbered record = id + line-text sha256 "
    "(resolved across hot + archive); unnumbered record = path + line-text "
    "sha256; immutable object = path + whole-file sha256"
)
LINE_TEXT_CALIBER = (
    "line text is the full physical line without trailing newline, newline "
    "normalized to LF, UTF-8 encoded, SHA-256 (64 lowercase hex)"
)
OBJECT_CALIBER = (
    "whole-file SHA-256 only for immutable objects (review report originals, "
    "external evidence bodies) and the package self digest; never for ledger "
    "rows"
)
PACKAGE_SELF_SCOPE = (
    "canonical JSON (UTF-8, sorted keys, compact separators) with top-level "
    "package_sha256 and checksums.package omitted"
)

_ARTIFACT_PATH_RE = re.compile(
    r"(?:\.governance/)?(?P<path>materials/[A-Za-z0-9_./\-]+/artifacts/"
    r"[A-Za-z0-9_.\-]+\.json)"
)
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")


# ── canonical serialization and self digest ────────────────────────────────


def canonical_json(payload):
    """Deterministic compact JSON (sorted keys, UTF-8 friendly)."""
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_package_bytes(package):
    return (canonical_json(package) + "\n").encode("utf-8")


def compute_package_sha256(package):
    """Self digest over the canonical body excluding the digest fields."""
    body = dict(package)
    body.pop("package_sha256", None)
    checksums = body.get("checksums")
    if isinstance(checksums, dict):
        projected = dict(checksums)
        projected.pop("package", None)
        body["checksums"] = projected
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


# ── small read-only helpers ────────────────────────────────────────────────


def _read_normalized_lines(path):
    import index_corpus
    with open(path, "rb") as handle:
        raw = handle.read()
    text = index_corpus.normalize_newlines(raw.decode("utf-8", "replace"))
    return text.split("\n")


def _sha256_text(text):
    import index_corpus
    return index_corpus.sha256_text(text)


def _numbered_reference(row):
    return {
        "kind": "numbered",
        "target": row.get("id"),
        "path": row.get("source_path"),
        "line": int(row.get("line_start") or 0),
        "line_text_sha256": row.get("row_sha256"),
    }


def _unnumbered_reference(path, line, line_sha256):
    return {
        "kind": "unnumbered",
        "target": path,
        "path": path,
        "line": int(line),
        "line_text_sha256": line_sha256,
    }


def _object_reference(path, file_sha256):
    return {
        "kind": "object",
        "target": path,
        "path": path,
        "file_sha256": file_sha256,
    }


def _missing_reference(reason, target=None, path=None):
    """Explicit fail-closed marker when no source line can be located."""
    return {
        "kind": "missing",
        "missing": True,
        "reason": str(reason or "missing_reference"),
        "target": target,
        "path": path,
    }


def _reference_is_missing(reference):
    return (not isinstance(reference, dict)
            or reference.get("missing") is True
            or reference.get("kind") == "missing")


def _read_lines_safe(path):
    """Normalized physical lines, or None when the file cannot be read."""
    try:
        return _read_normalized_lines(path)
    except OSError:
        return None


def _line_reference_from_lines(rel_path, lines, token, field_name=None):
    """Unnumbered reference to the physical line carrying ``token``.

    Never falls back to the first line: a missing token returns an explicit
    missing marker so callers can fail closed (design §4.2 reference unit).
    """
    if not token:
        return _missing_reference(
            "token_missing", target=token, path=rel_path)
    if lines is None:
        return _missing_reference(
            "source_file_missing", target=token, path=rel_path)
    if not lines or (len(lines) == 1 and lines[0] == ""):
        return _missing_reference(
            "source_file_empty", target=token, path=rel_path)
    pattern = None
    if field_name:
        pattern = re.compile(
            r'"%s"\s*:\s*"%s"' % (re.escape(field_name), re.escape(token)))
    chosen_index = None
    chosen_line = None
    if pattern is not None:
        for index, line in enumerate(lines, 1):
            if pattern.search(line):
                chosen_index, chosen_line = index, line
                break
    if chosen_line is None:
        quoted = re.compile(r'"%s"' % re.escape(token))
        for index, line in enumerate(lines, 1):
            if quoted.search(line):
                chosen_index, chosen_line = index, line
                break
    if chosen_line is None:
        for index, line in enumerate(lines, 1):
            if token in line:
                chosen_index, chosen_line = index, line
                break
    if chosen_line is None:
        return _missing_reference(
            "token_not_found", target=token, path=rel_path)
    return _unnumbered_reference(
        rel_path, chosen_index, _sha256_text(chosen_line))


def _normalize_governance_path(gov_dir, raw_path):
    """Normalize a path relative to the governance root when representable.

    Accepts governance-root-relative paths and absolute paths that resolve
    inside ``gov_dir`` (including a ``.governance/`` suffix under another
    root).  Returns ``(relative_posix_or_None, problem_or_None)``.
    """
    import citation_unit
    text = str(raw_path or "").strip()
    if not text:
        return None, "empty_path"
    parts, reason = citation_unit.normalize_rel_path(text)
    if not reason:
        return "/".join(parts), None
    try:
        gov_real = os.path.realpath(os.path.abspath(str(gov_dir)))
        gov_key = os.path.normcase(gov_real)
        posix = text.replace("\\", "/")
        candidate = text
        if os.path.isabs(candidate) or re.match(r"^[A-Za-z]:[\\/]", candidate):
            candidate_real = os.path.realpath(os.path.abspath(candidate))
            common = os.path.commonpath(
                [gov_key, os.path.normcase(candidate_real)])
            if common == gov_key:
                relative = os.path.relpath(
                    candidate_real, gov_real).replace("\\", "/")
                parts, inner_reason = citation_unit.normalize_rel_path(relative)
                if not inner_reason:
                    return "/".join(parts), None
        marker = "/.governance/"
        index = posix.find(marker)
        if index >= 0:
            parts, inner_reason = citation_unit.normalize_rel_path(
                posix[index + len(marker):])
            if not inner_reason:
                return "/".join(parts), None
    except (OSError, ValueError):
        pass
    return None, "outside_governance_root"


def _governance_missing_message():
    try:
        from index_status_view import (
            GOVERNANCE_MISSING_MESSAGE, GOVERNANCE_MISSING_REMEDY)
        return GOVERNANCE_MISSING_MESSAGE, GOVERNANCE_MISSING_REMEDY
    except Exception:
        return (
            "治理目录缺失：未找到 .governance/ 目录。",
            "在维护工作区运行（含 .governance/ 的项目根），或读取只读导出包；"
            "本命令不创建治理目录。")


# ── ledger / authority reads (read-only) ───────────────────────────────────


def _load_authority_events(gov_dir):
    """Read authority-ledger/events.jsonl with integrity checks, read-only.

    Reuses ``authority_ledger._read_events_raw`` (same jsonl seq + hash-chain
    integrity caliber as the writer).  Integrity problems and skipped lines
    are disclosed to callers so a damaged authority log can never silently
    claim ``state == "ok"``.
    """
    result = {
        "state": "absent",
        "events": [],
        "lines": {},
        "lines_text": [],
        "skipped_lines": 0,
        "integrity": {"ok": True, "problems": [], "lines": 0},
        "error": None,
    }
    path = os.path.join(str(gov_dir), "authority-ledger", "events.jsonl")
    if not os.path.isfile(path):
        return result
    try:
        lines = _read_normalized_lines(path)
    except OSError as exc:
        result["state"] = "unavailable"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    try:
        import authority_ledger as al
        events, integrity = al._read_events_raw(Path(path))
    except Exception as exc:
        result["state"] = "unavailable"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    loaded_events = [event for event in events if isinstance(event, dict)]
    events_by_seq = {}
    for event in loaded_events:
        seq = event.get("seq")
        if seq is not None and seq not in events_by_seq:
            events_by_seq[seq] = event
    line_info = {}
    nonempty = 0
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        nonempty += 1
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        seq = obj.get("seq")
        if seq is not None and seq in events_by_seq and seq not in line_info:
            line_info[seq] = {
                "line": index,
                "line_text_sha256": _sha256_text(line),
            }
    gov_text = str(gov_dir)
    problems = []
    for problem in integrity.get("problems") or []:
        problems.append(str(problem).replace(gov_text, ".governance")[:300])
    integrity_ok = bool(integrity.get("ok"))
    skipped_lines = max(0, nonempty - len(loaded_events))
    result.update({
        "state": "ok" if integrity_ok else "integrity_error",
        "events": loaded_events,
        "lines": line_info,
        "lines_text": lines,
        "skipped_lines": skipped_lines,
        "integrity": {
            "ok": integrity_ok,
            "problems": problems,
            "lines": int(integrity.get("lines") or 0),
        },
    })
    return result


def _row_preference(row, unit_id, task_id):
    path = str(row.get("source_path") or "")
    row_id = row.get("id")
    if path == "plan-tracker.md":
        path_rank = 0
    elif path.startswith("archive/tasks/"):
        path_rank = 1
    elif row.get("family") in ("plan", "archive-tasks"):
        path_rank = 2
    else:
        path_rank = 3
    target_rank = 0 if row_id == unit_id else (1 if row_id == task_id else 2)
    return (path_rank, target_rank, path, int(row.get("line_start") or 0))


def _active_unit_reference(rows, gov_dir, unit_id, task_id,
                           runtime_lines=None, locks_lines=None):
    """Resolve one active unit's §4.2 reference unit, fail-closed.

    Preference: exact unit ledger row (plan row) → unit's own
    ``flow-unit-runtime.json`` line → parent task ledger row → parent runtime
    line → ``agent-locks.json`` line carrying the session-bound task id →
    explicit missing marker.  There is no first-line fallback.
    """
    exact_rows = [row for row in rows if row.get("id") == unit_id]
    if exact_rows:
        chosen = min(
            exact_rows, key=lambda row: _row_preference(row, unit_id, task_id))
        return _numbered_reference(chosen)
    if runtime_lines is None:
        runtime_lines = _read_lines_safe(
            os.path.join(str(gov_dir), "flow-unit-runtime.json"))
    if locks_lines is None:
        locks_lines = _read_lines_safe(
            os.path.join(str(gov_dir), "agent-locks.json"))
    runtime_reference = _line_reference_from_lines(
        "flow-unit-runtime.json", runtime_lines, unit_id, "flow_unit_id")
    if not _reference_is_missing(runtime_reference):
        return runtime_reference
    parent_rows = [row for row in rows if row.get("id") == task_id]
    if parent_rows:
        chosen = min(
            parent_rows, key=lambda row: _row_preference(row, unit_id, task_id))
        return _numbered_reference(chosen)
    if task_id and task_id != unit_id:
        parent_runtime = _line_reference_from_lines(
            "flow-unit-runtime.json", runtime_lines, task_id, "flow_unit_id")
        if not _reference_is_missing(parent_runtime):
            return parent_runtime
    for token in (unit_id, task_id):
        if not token:
            continue
        locks_reference = _line_reference_from_lines(
            "agent-locks.json", locks_lines, token)
        if not _reference_is_missing(locks_reference):
            return locks_reference
    return _missing_reference(
        "no_source_line", target=unit_id, path="agent-locks.json")


# ── section builders ────────────────────────────────────────────────────────


def _active_unit_item(entry, reference):
    record = entry["record"]
    flags = entry.get("flags") or {}
    plan_row = entry.get("plan_row") or {}
    labels = []
    if entry.get("session"):
        labels.append("session")
    if flags.get("needs_verdict"):
        labels.append("needs_verdict")
    if flags.get("blocked"):
        labels.append("blocked")
    if flags.get("pending_review"):
        labels.append("review")
    return {
        "id": record["id"],
        "task_id": record.get("task_id") or record["id"],
        "title": record.get("title") or "",
        "runtime_status": record.get("runtime_status") or "unknown",
        "plan_status": flags.get("plan_status") or "",
        "priority": plan_row.get("priority") or "",
        "target_version": plan_row.get("target_version") or "",
        "phase": record.get("phase"),
        "gate": {
            "id": record.get("gate_id"),
            "status": record.get("gate_status"),
        },
        "session": bool(entry.get("session")),
        "flags": labels,
        "blockers": list(record.get("blockers") or []),
        "waiting_on": list(entry.get("waiting") or []),
        "open_children": list(entry.get("open_children") or []),
        "last_result": flags.get("last_result"),
        "reference": dict(reference),
    }


def _root_contract_item(entry, reference):
    record = entry["record"]
    contract = record.get("root_contract")
    if not isinstance(contract, dict) or not contract:
        return None
    item = {
        "unit_id": record["id"],
        "task_id": record.get("task_id") or record["id"],
    }
    for key in ("intent", "acceptance", "authority", "source", "criteria"):
        if key in contract and contract[key] is not None:
            item[key] = contract[key]
    item["reference"] = dict(reference)
    return item


def _pending_questions(gov_dir):
    """Active pending questions from the authoritative register, read-only."""
    result = {"state": "absent", "items": []}
    path = os.path.join(str(gov_dir), "pending-questions.json")
    if not os.path.isfile(path):
        return result
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        result["state"] = "unavailable"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        result["state"] = "parse_error"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    if (not isinstance(data, dict)
            or data.get("schema") != "pending-questions/1"
            or not isinstance(data.get("items"), list)):
        result["state"] = "parse_error"
        result["error"] = "pending-questions.json structure invalid"
        return result
    try:
        from checks.question_checks import _ACTIVE_STATES as active_states
    except Exception as exc:
        result["state"] = "unavailable"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    active_set = set(active_states)
    import index_corpus
    lines = index_corpus.normalize_newlines(
        raw.decode("utf-8", "replace")).split("\n")
    items = []
    for raw_item in data["items"]:
        if not isinstance(raw_item, dict):
            continue
        qid = raw_item.get("id")
        state = raw_item.get("state")
        if not isinstance(qid, str) or not qid or state not in active_set:
            continue
        questions = raw_item.get("questions")
        questions = questions if isinstance(questions, list) else []
        headers = []
        prompt = ""
        for question in questions:
            if not isinstance(question, dict):
                continue
            header = question.get("header")
            if isinstance(header, str) and header and header not in headers:
                headers.append(header[:80])
            if not prompt and isinstance(question.get("question"), str):
                prompt = question["question"].strip()
        if len(prompt) > 240:
            prompt = prompt[:240] + "…"
        items.append({
            "kind": "question",
            "id": qid,
            "state": state,
            "blocking": bool(raw_item.get("blocking")),
            "awaiting_result": bool(raw_item.get("awaiting_result")),
            "registered_at": raw_item.get("registered_at"),
            "last_asked_at": raw_item.get("last_asked_at"),
            "last_result": raw_item.get("last_result"),
            "headers": headers,
            "prompt": prompt,
            "reference": _line_reference_from_lines(
                "pending-questions.json", lines, qid, "id"),
        })
    items.sort(key=lambda item: item["id"])
    result["state"] = "ok"
    result["items"] = items
    return result


def _open_obligation_items(gov_dir, events_data):
    """Unsettled review recheck obligations from the authority-ledger fold."""
    if events_data.get("state") not in ("ok", "integrity_error"):
        return []
    if not events_data.get("events"):
        return []
    try:
        import authority_ledger as al
        state = al.fold_state(events_data["events"])
    except Exception:
        return []
    items = []
    event_lines = events_data.get("lines_text")
    for payload in state.get("open_recheck_obligations") or []:
        if not isinstance(payload, dict):
            continue
        key = al.obligation_key(payload)
        seq = payload.get("_seq")
        info = events_data.get("lines", {}).get(seq)
        if info:
            reference = _unnumbered_reference(
                "authority-ledger/events.jsonl", info["line"],
                info["line_text_sha256"])
        else:
            reference = _line_reference_from_lines(
                "authority-ledger/events.jsonl", event_lines, key)
        item = {
            "kind": "recheck_obligation",
            "id": key,
            "obligation_id": payload.get("obligation_id"),
            "task_id": payload.get("task_id"),
            "created_by": payload.get("created_by"),
            "prev_report": payload.get("prev_report"),
            "prev_report_sha256": payload.get("prev_report_sha256"),
            "reference": reference,
        }
        items.append(item)
    items.sort(key=lambda item: str(item.get("id") or ""))
    return items


def _pending_unit_items(active_entries, unit_refs):
    items = []
    for entry in active_entries:
        flags = entry.get("flags") or {}
        if (flags.get("needs_verdict") and not flags.get("blocked")
                and not flags.get("pending_review")):
            kind = "verdict"
        elif flags.get("blocked"):
            kind = "blocked"
        elif flags.get("pending_review"):
            kind = "review"
        elif flags.get("needs_verdict"):
            kind = "verdict"
        else:
            continue
        record = entry["record"]
        reference = unit_refs.get(record["id"])
        item = {
            "kind": kind,
            "id": record["id"],
            "task_id": record.get("task_id") or record["id"],
            "title": record.get("title") or "",
            "runtime_status": record.get("runtime_status") or "unknown",
            "plan_status": flags.get("plan_status") or "",
            "blockers": list(record.get("blockers") or []),
            "waiting_on": list(entry.get("waiting") or []),
            "last_result": flags.get("last_result"),
        }
        if reference is not None:
            item["reference"] = dict(reference)
        items.append(item)
    return items


def _pending_decisions_section(gov_dir, active_entries, unit_refs, events_data):
    questions = _pending_questions(gov_dir)
    items = list(questions["items"])
    items.extend(_open_obligation_items(gov_dir, events_data))
    items.extend(_pending_unit_items(active_entries, unit_refs))
    order = {
        "question": 0,
        "recheck_obligation": 1,
        "verdict": 2,
        "blocked": 3,
        "review": 4,
    }
    items.sort(key=lambda item: (
        order.get(item.get("kind"), 9), str(item.get("id") or "")))
    by_kind = {}
    for item in items:
        kind = str(item.get("kind") or "unknown")
        by_kind[kind] = by_kind.get(kind, 0) + 1
    by_kind = {key: by_kind[key] for key in sorted(by_kind)}
    integrity = events_data.get("integrity") or {}
    state = {
        "questions": questions.get("state"),
        "authority_events": events_data.get("state"),
        "authority_events_integrity": {
            "ok": bool(integrity.get("ok")),
            "problems": list(integrity.get("problems") or []),
            "lines": int(integrity.get("lines") or 0),
        },
        "authority_events_skipped_lines": int(
            events_data.get("skipped_lines") or 0),
    }
    if questions.get("error"):
        state["questions_error"] = str(questions.get("error"))[:300]
    return {
        "total": len(items),
        "by_kind": by_kind,
        "state": state,
        "items": items,
    }


def _recent_decisions_section(rows, limit):
    selected = {}
    for row in rows:
        row_id = str(row.get("id") or "")
        if not row_id.startswith("DEC-"):
            continue
        if not re.match(r"^DEC-\d+$", row_id):
            continue
        path = str(row.get("source_path") or "")
        if not (path == "decision-log.md"
                or path.startswith("archive/decisions/")):
            continue
        number = int(row_id.split("-", 1)[1])
        preference = (
            number,
            0 if path == "decision-log.md" else 1,
            path,
            int(row.get("line_start") or 0),
        )
        existing = selected.get(row_id)
        if existing is None or preference < existing[0]:
            selected[row_id] = (preference, row)
    ordered = sorted(
        selected.items(),
        key=lambda pair: pair[1][0][0],
        reverse=True,
    )
    items = []
    for row_id, (_preference, row) in ordered[:max(0, int(limit))]:
        items.append({
            "id": row_id,
            "date": row.get("date"),
            "summary": row.get("brief") or "",
            "task_id": row.get("task_id"),
            "path": row.get("source_path"),
            "line": int(row.get("line_start") or 0),
            "line_text_sha256": row.get("row_sha256"),
            "reference": _numbered_reference(row),
        })
    return {
        "limit": int(limit),
        "total_available": len(selected),
        "items": items,
    }


def _immutable_objects(gov_dir, events_data, rows, active_ids):
    """Collect immutable-object references, disclosing unresolved paths.

    Returns ``(items, unresolved)``.  A report path is normalized relative to
    the governance root when representable (including governance-root absolute
    paths); paths that stay outside the root are disclosed in ``unresolved``
    instead of being silently skipped.
    """
    import citation_unit
    objects = {}
    unresolved = []
    latest_reviews = {}
    for event in events_data.get("events") or []:
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        task_id = payload.get("task_id")
        report_path = payload.get("report_path")
        if (not isinstance(task_id, str) or task_id not in active_ids
                or not isinstance(report_path, str) or not report_path):
            continue
        seq = event.get("seq")
        seq_key = seq if isinstance(seq, (int, float)) else 0
        previous = latest_reviews.get(task_id)
        if previous is None or seq_key >= previous[0]:
            latest_reviews[task_id] = (seq_key, report_path, seq)

    def add_unresolved(role, unit_id, raw_path, reason):
        unresolved.append({
            "role": role,
            "unit_id": unit_id,
            "path": str(raw_path),
            "reason": reason,
        })

    def add_object(role, normalized, file_sha, status, unit_id,
                   source_path=None, source_line=None, event_seq=None):
        if normalized in objects:
            return
        entry = {
            "role": role,
            "path": normalized,
            "file_sha256": file_sha,
            "status": status,
            "unit_id": unit_id,
        }
        if source_path is not None:
            entry["source_path"] = source_path
        if source_line is not None:
            entry["source_line"] = int(source_line)
        if event_seq is not None:
            entry["source_event_seq"] = event_seq
        entry["reference"] = _object_reference(normalized, file_sha)
        objects[normalized] = entry

    for task_id in sorted(latest_reviews):
        _seq_key, report_path, seq = latest_reviews[task_id]
        normalized, problem = _normalize_governance_path(gov_dir, report_path)
        if problem:
            add_unresolved("review_report", task_id, report_path, problem)
            continue
        full, status = citation_unit.safe_governance_path(
            str(gov_dir), normalized)
        if status is None:
            file_sha = citation_unit.sha256_file(full)
            object_status = "ok"
        else:
            file_sha = None
            object_status = (
                "missing" if status == "path_not_found" else status)
        add_object(
            "review_report", normalized, file_sha, object_status, task_id,
            event_seq=seq)

    for row in rows:
        owners = {row.get("task_id"), row.get("id")} & active_ids
        if not owners:
            continue
        text = str(row.get("text") or "")
        if "artifacts/" not in text:
            continue
        for match in _ARTIFACT_PATH_RE.finditer(text):
            raw_path = match.group("path")
            normalized, problem = _normalize_governance_path(
                gov_dir, raw_path)
            if problem:
                add_unresolved(
                    "external_body", sorted(owners)[0], raw_path, problem)
                continue
            if normalized in objects:
                continue
            full, status = citation_unit.safe_governance_path(
                str(gov_dir), normalized)
            if status is None:
                file_sha = citation_unit.sha256_file(full)
                object_status = "ok"
            else:
                file_sha = None
                object_status = (
                    "missing" if status == "path_not_found" else status)
            add_object(
                "external_body", normalized, file_sha, object_status,
                sorted(owners)[0], source_path=row.get("source_path"),
                source_line=row.get("line_start"))
    unresolved.sort(key=lambda item: (
        item.get("role"), item.get("unit_id"), item.get("path"),
        item.get("reason")))
    return [objects[key] for key in sorted(objects)], unresolved


def _checksums_section(active_items, root_items, pending_items,
                       recent_items, immutable_items):
    references = []

    def add_references(section, items, key_fn):
        for item in items:
            reference = item.get("reference")
            entry = {
                "section": section,
                "key": key_fn(item),
            }
            if isinstance(reference, dict):
                entry.update(reference)
            references.append(entry)

    add_references("active_units", active_items,
                   lambda item: str(item.get("id")))
    add_references("root_contracts", root_items,
                   lambda item: str(item.get("unit_id")))
    add_references(
        "pending_decisions", pending_items,
        lambda item: "%s:%s" % (item.get("kind"), item.get("id")))
    add_references("recent_decisions", recent_items,
                   lambda item: str(item.get("id")))

    objects = []
    for item in immutable_items:
        reference = item.get("reference")
        entry = {
            "section": "immutable_objects",
            "key": str(item.get("path") or ""),
            "role": item.get("role"),
        }
        if isinstance(reference, dict):
            entry.update(reference)
        objects.append(entry)
    counts = {
        "records": len(references),
        "numbered": sum(
            1 for entry in references
            if entry.get("kind") == "numbered"),
        "unnumbered": sum(
            1 for entry in references
            if entry.get("kind") == "unnumbered"),
        "missing": sum(
            1 for entry in references
            if entry.get("kind") == "missing" or entry.get("missing")),
        "objects": len(objects),
    }
    return {
        "schema": CHECKSUMS_SCHEMA,
        "caliber": REFERENCE_CALIBER,
        "counts": counts,
        "references": references,
        "objects": objects,
    }


# ── export payload ──────────────────────────────────────────────────────────


def _finalize_package(payload):
    digest = compute_package_sha256(payload)
    payload["checksums"]["package"] = {
        "kind": "object",
        "target": "export_package",
        "path": None,
        "file_sha256": digest,
        "hash_scope": PACKAGE_SELF_SCOPE,
    }
    payload["package_sha256"] = digest
    return payload


def _empty_payload(status, message="", remedy=""):
    payload = {
        "schema": PACKAGE_SCHEMA,
        "status": status,
        "kind": "handoff-export",
        "authority": AUTHORITY_CALIBER,
        "caliber": {
            "reference_unit": REFERENCE_CALIBER,
            "line_text_sha256": LINE_TEXT_CALIBER,
            "object_sha256": OBJECT_CALIBER,
        },
        "source": {"governance_root": ".governance"},
        "project": {"name": "", "goal": ""},
        "active_units": {"total": 0, "items": []},
        "root_contracts": {
            "total": 0, "items": [], "missing_unit_ids": []},
        "pending_decisions": {
            "total": 0, "by_kind": {}, "state": {}, "items": []},
        "recent_decisions": {
            "limit": 0, "total_available": 0, "items": []},
        "immutable_objects": {
            "total": 0, "items": [], "unresolved": []},
        "degraded_reasons": [],
        "checksums": {
            "schema": CHECKSUMS_SCHEMA,
            "caliber": REFERENCE_CALIBER,
            "counts": {
                "records": 0, "numbered": 0, "unnumbered": 0,
                "missing": 0, "objects": 0},
            "references": [],
            "objects": [],
        },
    }
    if message:
        payload["message"] = message
    if remedy:
        payload["remedy"] = remedy
    return _finalize_package(payload)


def _missing_payload():
    message, remedy = _governance_missing_message()
    return _empty_payload("governance_missing", message, remedy)


def _unavailable_payload(message):
    return _empty_payload("unavailable", message)


def _degraded_reasons(active_items, root_items, pending_section,
                      recent_section, immutable_items, unresolved):
    degraded = []
    section_specs = (
        ("active_units", active_items, lambda item: str(item.get("id"))),
        ("root_contracts", root_items,
         lambda item: str(item.get("unit_id"))),
        ("pending_decisions", pending_section.get("items") or [],
         lambda item: "%s:%s" % (item.get("kind"), item.get("id"))),
        ("recent_decisions", recent_section.get("items") or [],
         lambda item: str(item.get("id"))),
    )
    for section_name, items, key_fn in section_specs:
        for item in items:
            reference = item.get("reference")
            if _reference_is_missing(reference):
                reason = (reference.get("reason")
                          if isinstance(reference, dict) else "reference_missing")
                degraded.append({
                    "kind": "missing_reference",
                    "section": section_name,
                    "key": key_fn(item),
                    "reason": reason or "reference_missing",
                })
    state = pending_section.get("state") or {}
    questions_state = state.get("questions")
    if questions_state in ("parse_error", "unavailable"):
        degraded.append({
            "kind": "pending_questions_not_ok",
            "state": questions_state,
        })
    events_state = state.get("authority_events")
    if events_state in ("integrity_error", "unavailable"):
        integrity = state.get("authority_events_integrity") or {}
        degraded.append({
            "kind": "authority_events_not_ok",
            "state": events_state,
            "problems": list(integrity.get("problems") or []),
            "skipped_lines": int(
                state.get("authority_events_skipped_lines") or 0),
        })
    for item in immutable_items:
        if item.get("status") != "ok":
            degraded.append({
                "kind": "immutable_object_not_ok",
                "role": item.get("role"),
                "path": item.get("path"),
                "status": item.get("status"),
                "unit_id": item.get("unit_id"),
            })
    for item in unresolved:
        degraded.append({
            "kind": "unresolved_immutable_object",
            "role": item.get("role"),
            "path": item.get("path"),
            "reason": item.get("reason"),
            "unit_id": item.get("unit_id"),
        })
    degraded.sort(key=lambda item: canonical_json(item))
    return degraded


def build_export_payload(host_root, gov_dir=None,
                         recent_decisions=DEFAULT_RECENT_DECISIONS):
    """Build the read-only handoff export payload (no writes)."""
    root = Path(host_root)
    governance = Path(gov_dir) if gov_dir is not None else root / ".governance"
    limit = int(recent_decisions)
    if limit < 0 or limit > MAX_RECENT_DECISIONS:
        raise ValueError(
            "recent_decisions must be between 0 and %d" % MAX_RECENT_DECISIONS)
    if not governance.is_dir():
        return _missing_payload()

    try:
        import bootstrap_compact_index
        import citation_unit
        import governance_progress
        definition = bootstrap_compact_index.DEFINITION
        projection = governance_progress.active_unit_entries(
            root, governance)
        ledger = citation_unit.load_ledger_index(str(governance))
    except Exception as exc:
        return _unavailable_payload(
            "%s: %s" % (type(exc).__name__, exc))

    entries = projection.get("entries") or []
    rows = ledger.get("rows") or []
    plan_info = projection.get("plan_info") or {}
    events_data = _load_authority_events(governance)
    runtime_lines = _read_lines_safe(
        os.path.join(str(governance), "flow-unit-runtime.json"))
    locks_lines = _read_lines_safe(
        os.path.join(str(governance), "agent-locks.json"))

    active_items = []
    unit_refs = {}
    for entry in entries:
        record = entry["record"]
        task_id = record.get("task_id") or record["id"]
        reference = _active_unit_reference(
            rows, governance, record["id"], task_id,
            runtime_lines=runtime_lines, locks_lines=locks_lines)
        unit_refs[record["id"]] = reference
        active_items.append(_active_unit_item(entry, reference))

    root_items = []
    missing_contract_ids = []
    for entry in entries:
        record = entry["record"]
        reference = unit_refs.get(record["id"])
        if reference is None:
            reference = _active_unit_reference(
                rows, governance, record["id"],
                record.get("task_id") or record["id"],
                runtime_lines=runtime_lines, locks_lines=locks_lines)
        item = _root_contract_item(entry, reference)
        if item is None:
            missing_contract_ids.append(record["id"])
        else:
            root_items.append(item)

    pending_section = _pending_decisions_section(
        governance, entries, unit_refs, events_data)
    recent_section = _recent_decisions_section(rows, limit)
    active_ids = set()
    for entry in entries:
        record = entry["record"]
        active_ids.add(record["id"])
        active_ids.add(record.get("task_id") or record["id"])
    immutable_items, immutable_unresolved = _immutable_objects(
        governance, events_data, rows, active_ids)

    checksums = _checksums_section(
        active_items, root_items, pending_section["items"],
        recent_section["items"], immutable_items)
    degraded = _degraded_reasons(
        active_items, root_items, pending_section, recent_section,
        immutable_items, immutable_unresolved)

    payload = {
        "schema": PACKAGE_SCHEMA,
        "status": "ok" if not degraded else "degraded",
        "kind": "handoff-export",
        "authority": AUTHORITY_CALIBER,
        "caliber": {
            "reference_unit": REFERENCE_CALIBER,
            "line_text_sha256": LINE_TEXT_CALIBER,
            "object_sha256": OBJECT_CALIBER,
            "active_unit_definition": definition,
            "deterministic": (
                "no timestamps and no absolute paths; identical governance "
                "state produces identical canonical bytes"),
        },
        "source": {"governance_root": ".governance"},
        "project": {
            "name": plan_info.get("project_name") or "",
            "goal": plan_info.get("project_goal") or "",
        },
        "active_units": {
            "total": len(active_items),
            "definition": definition,
            "items": active_items,
        },
        "root_contracts": {
            "total": len(root_items),
            "items": root_items,
            "missing_unit_ids": missing_contract_ids,
        },
        "pending_decisions": pending_section,
        "recent_decisions": recent_section,
        "immutable_objects": {
            "total": len(immutable_items),
            "items": immutable_items,
            "unresolved": immutable_unresolved,
        },
        "degraded_reasons": degraded,
        "checksums": checksums,
    }
    if degraded:
        payload["message"] = (
            "export degraded: see degraded_reasons; --verify will not "
            "return ok")
    return _finalize_package(payload)


# ── verification (read-only against the governance root) ────────────────────


def _validate_reference(entry, gov_dir, ledger):
    import citation_unit
    if entry.get("kind") == "missing" or entry.get("missing") is True:
        return False, "missing_reference"
    kind = entry.get("kind")
    if kind not in ("numbered", "unnumbered", "object"):
        return False, "invalid_reference_kind"
    if kind == "object":
        fingerprint = entry.get("file_sha256")
    else:
        fingerprint = entry.get("line_text_sha256")
    if (not isinstance(fingerprint, str)
            or not _FINGERPRINT_RE.match(fingerprint)):
        return False, "invalid_fingerprint"
    if kind == "numbered":
        target = entry.get("target")
        if not isinstance(target, str) or not target:
            return False, "invalid_reference"
        reference = {
            "kind": "numbered",
            "target": target,
            "path": entry.get("path"),
            "fingerprint": fingerprint,
        }
        return citation_unit.validate_reference(
            reference, str(gov_dir), ledger)
    path = entry.get("path") or entry.get("target")
    if not isinstance(path, str) or not path:
        return False, "path_rejected"
    reference = {
        "kind": kind,
        "target": path,
        "path": path,
        "fingerprint": fingerprint,
    }
    return citation_unit.validate_reference(reference, str(gov_dir), ledger)


def _validate_object_entry(entry, gov_dir):
    import citation_unit
    path = entry.get("path") or entry.get("target")
    expected = entry.get("file_sha256")
    if not isinstance(path, str) or not path:
        return False, "path_rejected", None
    _parts, reason = citation_unit.normalize_rel_path(path)
    if reason:
        return False, "path_rejected", None
    if expected is None:
        return False, "object_missing", None
    if not isinstance(expected, str) or not _FINGERPRINT_RE.match(expected):
        return False, "invalid_fingerprint", None
    full, status = citation_unit.safe_governance_path(str(gov_dir), path)
    if status == "path_rejected":
        return False, "path_rejected", None
    if status == "path_not_found":
        return False, "object_missing", None
    try:
        actual = citation_unit.sha256_file(full)
    except OSError:
        return False, "object_missing", None
    if actual == expected:
        return True, None, actual
    return False, "object_hash_mismatch", actual


def _reference_fields(entry):
    return {
        field: entry.get(field)
        for field in ("kind", "target", "path", "line", "line_text_sha256",
                      "file_sha256", "missing", "reason")
    }


def _check_manifest_consistency(package):
    issues = []
    checksums = package.get("checksums")
    if not isinstance(checksums, dict):
        return [{"kind": "checksums_missing"}]
    if checksums.get("schema") != CHECKSUMS_SCHEMA:
        issues.append({
            "kind": "checksums_schema_mismatch",
            "declared": checksums.get("schema"),
        })
    manifest_refs = checksums.get("references")
    if not isinstance(manifest_refs, list):
        issues.append({"kind": "manifest_references_not_list"})
        manifest_refs = []
    manifest_map = {}
    for entry in manifest_refs:
        if not isinstance(entry, dict):
            issues.append({"kind": "manifest_reference_not_object"})
            continue
        key = (str(entry.get("section")), str(entry.get("key")))
        if key in manifest_map:
            issues.append({
                "kind": "manifest_reference_duplicate",
                "section": key[0], "key": key[1],
            })
        manifest_map[key] = entry
    seen = set()

    def compare_reference(section, item, key):
        full_key = (section, str(key))
        seen.add(full_key)
        manifest_entry = manifest_map.get(full_key)
        if manifest_entry is None:
            issues.append({
                "kind": "manifest_entry_missing",
                "section": section, "key": str(key),
            })
            return
        reference = item.get("reference")
        if not isinstance(reference, dict):
            issues.append({
                "kind": "record_reference_missing",
                "section": section, "key": str(key),
            })
            return
        if _reference_fields(manifest_entry) != _reference_fields(reference):
            issues.append({
                "kind": "manifest_reference_mismatch",
                "section": section, "key": str(key),
            })

    sections = package
    section_specs = (
        ("active_units", lambda item: str(item.get("id"))),
        ("root_contracts", lambda item: str(item.get("unit_id"))),
        ("pending_decisions",
         lambda item: "%s:%s" % (item.get("kind"), item.get("id"))),
        ("recent_decisions", lambda item: str(item.get("id"))),
    )
    for section_name, key_fn in section_specs:
        section = sections.get(section_name)
        items = section.get("items") if isinstance(section, dict) else None
        if not isinstance(items, list):
            issues.append({
                "kind": "section_items_missing", "section": section_name})
            continue
        for item in items:
            if not isinstance(item, dict):
                issues.append({
                    "kind": "section_item_not_object",
                    "section": section_name,
                })
                continue
            compare_reference(section_name, item, key_fn(item))
    for key in sorted(set(manifest_map) - seen):
        issues.append({
            "kind": "manifest_entry_extra",
            "section": key[0], "key": key[1],
        })

    manifest_objects = checksums.get("objects")
    if not isinstance(manifest_objects, list):
        issues.append({"kind": "manifest_objects_not_list"})
        manifest_objects = []
    object_map = {}
    for entry in manifest_objects:
        if not isinstance(entry, dict):
            issues.append({"kind": "manifest_object_not_object"})
            continue
        key = str(entry.get("key") or entry.get("path"))
        if key in object_map:
            issues.append({
                "kind": "manifest_object_duplicate", "key": key})
        object_map[key] = entry
    section = package.get("immutable_objects")
    object_items = section.get("items") if isinstance(section, dict) else None
    if not isinstance(object_items, list):
        issues.append({
            "kind": "section_items_missing",
            "section": "immutable_objects",
        })
        object_items = []
    seen_objects = set()
    for item in object_items:
        if not isinstance(item, dict):
            issues.append({
                "kind": "section_item_not_object",
                "section": "immutable_objects",
            })
            continue
        key = str(item.get("path") or "")
        seen_objects.add(key)
        manifest_entry = object_map.get(key)
        if manifest_entry is None:
            issues.append({
                "kind": "manifest_entry_missing",
                "section": "immutable_objects", "key": key,
            })
            continue
        reference = item.get("reference")
        if not isinstance(reference, dict):
            issues.append({
                "kind": "record_reference_missing",
                "section": "immutable_objects", "key": key,
            })
            continue
        fields = ("kind", "target", "path", "file_sha256")
        if (any(manifest_entry.get(field) != reference.get(field)
                for field in fields)
                or manifest_entry.get("role") != item.get("role")):
            issues.append({
                "kind": "manifest_reference_mismatch",
                "section": "immutable_objects", "key": key,
            })
    for key in sorted(set(object_map) - seen_objects):
        issues.append({
            "kind": "manifest_entry_extra",
            "section": "immutable_objects", "key": key,
        })
    package_block = checksums.get("package")
    declared = package.get("package_sha256")
    if not isinstance(package_block, dict):
        issues.append({"kind": "package_block_missing"})
    else:
        if (package_block.get("kind") != "object"
                or package_block.get("target") != "export_package"
                or package_block.get("file_sha256") != declared):
            issues.append({
                "kind": "package_block_mismatch",
                "declared": package_block.get("file_sha256"),
                "package_sha256": declared,
            })
    # Section totals and checksum counts must agree with the listed items and
    # the reference/object manifest.
    expected_counts = {
        "records": len(manifest_refs),
        "numbered": sum(
            1 for entry in manifest_refs
            if isinstance(entry, dict) and entry.get("kind") == "numbered"),
        "unnumbered": sum(
            1 for entry in manifest_refs
            if isinstance(entry, dict) and entry.get("kind") == "unnumbered"),
        "missing": sum(
            1 for entry in manifest_refs
            if isinstance(entry, dict)
            and (entry.get("kind") == "missing" or entry.get("missing"))),
        "objects": len(manifest_objects),
    }
    for section_name, _key_fn in section_specs:
        section = sections.get(section_name)
        if not isinstance(section, dict):
            continue
        items = section.get("items")
        total = section.get("total")
        if isinstance(items, list) and isinstance(total, int):
            if total != len(items):
                issues.append({
                    "kind": "section_total_mismatch",
                    "section": section_name,
                    "declared": total,
                    "actual": len(items),
                })
    immutable_section = package.get("immutable_objects")
    if isinstance(immutable_section, dict):
        total = immutable_section.get("total")
        if isinstance(total, int) and total != len(object_items):
            issues.append({
                "kind": "section_total_mismatch",
                "section": "immutable_objects",
                "declared": total,
                "actual": len(object_items),
            })
    counts = checksums.get("counts")
    if not isinstance(counts, dict):
        issues.append({"kind": "counts_missing"})
    else:
        for field, value in expected_counts.items():
            if counts.get(field) != value:
                issues.append({
                    "kind": "counts_mismatch",
                    "field": field,
                    "declared": counts.get(field),
                    "actual": value,
                })
    return issues


def verify_package(package, governance_root, raw_bytes=None):
    """Verify a handoff package against the live governance root (read-only)."""
    file_sha = (hashlib.sha256(raw_bytes).hexdigest()
                if raw_bytes is not None else None)
    if not isinstance(package, dict):
        return {
            "schema": VERIFY_SCHEMA,
            "status": "invalid_package",
            "reason": "package is not a JSON object",
            "package_file_sha256": file_sha,
            "checksum_manifest": {"ok": False, "issues": []},
            "counts": {
                "records_checked": 0, "records_passed": 0,
                "records_failed": 0, "objects_checked": 0,
                "objects_passed": 0, "objects_failed": 0,
                "mismatches": 0, "missing": 0,
            },
            "mismatches": [],
            "missing": [],
            "objects": [],
        }
    if package.get("schema") != PACKAGE_SCHEMA:
        return {
            "schema": VERIFY_SCHEMA,
            "status": "invalid_package",
            "reason": "unsupported package schema",
            "package_schema": package.get("schema"),
            "package_file_sha256": file_sha,
            "checksum_manifest": {"ok": False, "issues": []},
            "counts": {
                "records_checked": 0, "records_passed": 0,
                "records_failed": 0, "objects_checked": 0,
                "objects_passed": 0, "objects_failed": 0,
                "mismatches": 0, "missing": 0,
            },
            "mismatches": [],
            "missing": [],
            "objects": [],
        }
    if package.get("status") != "ok":
        return {
            "schema": VERIFY_SCHEMA,
            "status": "invalid_package",
            "reason": "package_status_not_ok",
            "package_status": package.get("status"),
            "package_schema": package.get("schema"),
            "package_file_sha256": file_sha,
            "checksum_manifest": {"ok": False, "issues": []},
            "counts": {
                "records_checked": 0, "records_passed": 0,
                "records_failed": 0, "objects_checked": 0,
                "objects_passed": 0, "objects_failed": 0,
                "mismatches": 0, "missing": 0,
            },
            "mismatches": [],
            "missing": [],
            "objects": [],
        }
    computed = compute_package_sha256(package)
    declared = package.get("package_sha256")
    self_ok = isinstance(declared, str) and declared == computed
    manifest_issues = _check_manifest_consistency(package)
    mismatches = []
    missing = []
    if not self_ok:
        mismatches.append({
            "section": "package",
            "key": "package_sha256",
            "kind": "object",
            "target": "export_package",
            "path": None,
            "reason": "package_sha256_mismatch",
            "declared": declared,
            "computed": computed,
        })
    checksums = package.get("checksums")
    if not isinstance(checksums, dict):
        checksums = {}
    gov_dir = Path(governance_root)
    base = {
        "schema": VERIFY_SCHEMA,
        "package_schema": package.get("schema"),
        "package_sha256": {
            "declared": declared,
            "computed": computed,
            "ok": self_ok,
            "scope": PACKAGE_SELF_SCOPE,
        },
        "package_file_sha256": file_sha,
        "checksum_manifest": {
            "ok": not manifest_issues,
            "issues": manifest_issues,
        },
        "mismatches": mismatches,
        "missing": missing,
        "objects": [],
    }
    if not gov_dir.is_dir():
        message, remedy = _governance_missing_message()
        base.update({
            "status": "governance_missing",
            "message": message,
            "remedy": remedy,
            "counts": {
                "records_checked": 0, "records_passed": 0,
                "records_failed": 0, "objects_checked": 0,
                "objects_passed": 0, "objects_failed": 0,
                "mismatches": len(mismatches), "missing": len(missing),
            },
        })
        return base

    import citation_unit
    ledger = citation_unit.load_ledger_index(str(gov_dir))
    references = checksums.get("references")
    if not isinstance(references, list):
        references = []
    records_checked = 0
    records_passed = 0
    for entry in references:
        records_checked += 1
        if not isinstance(entry, dict):
            mismatch = {
                "section": "checksums",
                "key": None,
                "kind": None,
                "target": None,
                "path": None,
                "reason": "invalid_reference",
            }
            mismatches.append(mismatch)
            continue
        ok, reason = _validate_reference(entry, gov_dir, ledger)
        if ok:
            records_passed += 1
            continue
        mismatch = {
            "section": entry.get("section"),
            "key": entry.get("key"),
            "kind": entry.get("kind"),
            "target": entry.get("target"),
            "path": entry.get("path"),
            "line": entry.get("line"),
            "line_text_sha256": entry.get("line_text_sha256"),
            "reason": reason,
        }
        if entry.get("reason"):
            mismatch["detail"] = entry.get("reason")
        if entry.get("missing") is True:
            mismatch["missing"] = True
        mismatches.append(mismatch)
        if reason in ("id_not_found", "path_not_found", "object_missing",
                      "missing_reference"):
            missing.append(dict(mismatch))

    manifest_objects = checksums.get("objects")
    if not isinstance(manifest_objects, list):
        manifest_objects = []
    objects_checked = 0
    objects_passed = 0
    object_reports = []
    for entry in manifest_objects:
        objects_checked += 1
        if not isinstance(entry, dict):
            object_reports.append({
                "path": None, "ok": False, "reason": "invalid_object"})
            mismatches.append({
                "section": "immutable_objects",
                "key": None,
                "kind": "object",
                "target": None,
                "path": None,
                "reason": "invalid_object",
            })
            continue
        ok, reason, actual = _validate_object_entry(entry, gov_dir)
        object_reports.append({
            "role": entry.get("role"),
            "path": entry.get("path"),
            "declared_file_sha256": entry.get("file_sha256"),
            "actual_file_sha256": actual,
            "ok": ok,
            "reason": reason,
        })
        if ok:
            objects_passed += 1
            continue
        mismatch = {
            "section": "immutable_objects",
            "key": entry.get("key"),
            "kind": "object",
            "target": entry.get("target"),
            "path": entry.get("path"),
            "file_sha256": entry.get("file_sha256"),
            "reason": reason,
        }
        mismatches.append(mismatch)
        if reason in ("object_missing", "path_rejected"):
            missing.append(dict(mismatch))

    immutable_section = package.get("immutable_objects")
    unresolved = (immutable_section.get("unresolved")
                  if isinstance(immutable_section, dict) else None)
    if isinstance(unresolved, list):
        for item in unresolved:
            if not isinstance(item, dict):
                continue
            mismatch = {
                "section": "immutable_objects",
                "key": item.get("path"),
                "kind": "object",
                "target": item.get("path"),
                "path": item.get("path"),
                "reason": "unresolved_immutable_object",
                "detail": item.get("reason"),
            }
            mismatches.append(mismatch)
            missing.append(dict(mismatch))

    status = (
        "ok" if (self_ok and not manifest_issues and not mismatches)
        else "mismatch")
    base.update({
        "status": status,
        "counts": {
            "records_checked": records_checked,
            "records_passed": records_passed,
            "records_failed": records_checked - records_passed,
            "objects_checked": objects_checked,
            "objects_passed": objects_passed,
            "objects_failed": objects_checked - objects_passed,
            "mismatches": len(mismatches),
            "missing": len(missing),
        },
        "objects": object_reports,
    })
    return base


# ── text rendering ──────────────────────────────────────────────────────────


def format_text(payload):
    schema = payload.get("schema")
    if schema == VERIFY_SCHEMA:
        return format_verify_text(payload)
    if schema == WRITE_SCHEMA:
        return "handoff-export: status %s package_sha256 %s" % (
            payload.get("status"), payload.get("package_sha256"))
    lines = ["=== Governance Handoff Export (%s) ===" % schema]
    status = payload.get("status")
    if status != "ok":
        lines.append("status: %s" % status)
        if payload.get("message"):
            lines.append("message: %s" % payload.get("message"))
        if payload.get("remedy"):
            lines.append("remedy: %s" % payload.get("remedy"))
        for reason in payload.get("degraded_reasons") or []:
            lines.append("  - degraded: %s %s" % (
                reason.get("kind"), reason.get("key") or reason.get("path")))
        return "\n".join(lines)
    active = payload.get("active_units") or {}
    roots = payload.get("root_contracts") or {}
    pending = payload.get("pending_decisions") or {}
    recent = payload.get("recent_decisions") or {}
    objects = payload.get("immutable_objects") or {}
    checksums = payload.get("checksums") or {}
    lines.append(
        "active_units: %s | root_contracts: %s | pending_decisions: %s | "
        "recent_decisions: %s | immutable_objects: %s" % (
            active.get("total", 0), roots.get("total", 0),
            pending.get("total", 0), recent.get("total", 0),
            objects.get("total", 0)))
    counts = checksums.get("counts") or {}
    lines.append(
        "checksums: records %s (numbered %s, unnumbered %s), objects %s" % (
            counts.get("records", 0), counts.get("numbered", 0),
            counts.get("unnumbered", 0), counts.get("objects", 0)))
    lines.append("package_sha256: %s" % payload.get("package_sha256"))
    for item in recent.get("items") or []:
        lines.append("  - %s %s %s" % (
            item.get("id"), item.get("date") or "", item.get("summary") or ""))
    return "\n".join(lines)


def format_verify_text(report):
    lines = ["=== Governance Handoff Verify (%s) ===" % report.get("schema")]
    lines.append("status: %s" % report.get("status"))
    if report.get("reason"):
        lines.append("reason: %s" % report.get("reason"))
    if report.get("package_status"):
        lines.append("package_status: %s" % report.get("package_status"))
    counts = report.get("counts") or {}
    lines.append(
        "records: %s/%s passed | objects: %s/%s passed | mismatches: %s | "
        "missing: %s" % (
            counts.get("records_passed", 0),
            counts.get("records_checked", 0),
            counts.get("objects_passed", 0),
            counts.get("objects_checked", 0),
            counts.get("mismatches", 0), counts.get("missing", 0)))
    if report.get("package_file_sha256"):
        lines.append("package_file_sha256: %s"
                     % report.get("package_file_sha256"))
    for mismatch in report.get("mismatches") or []:
        lines.append("  - %s %s: %s" % (
            mismatch.get("section"), mismatch.get("key"),
            mismatch.get("reason")))
    return "\n".join(lines)


# ── CLI plumbing ────────────────────────────────────────────────────────────


def _write_stdout_text(text):
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        try:
            buffer.write(text.encode("utf-8"))
            buffer.flush()
            return
        except Exception:
            pass
    sys.stdout.write(text)


def _emit_payload(payload, fmt):
    if fmt == "text":
        _write_stdout_text(format_text(payload) + "\n")
    else:
        _write_stdout_text(canonical_json(payload) + "\n")


def _output_path_rejection(output, gov_dir):
    try:
        out_real = os.path.realpath(
            os.path.abspath(os.path.expanduser(str(output))))
        gov_real = os.path.realpath(os.path.abspath(str(gov_dir)))
    except (OSError, ValueError):
        return "output path is not resolvable"
    out_key = os.path.normcase(out_real)
    gov_key = os.path.normcase(gov_real)
    try:
        common = os.path.commonpath([gov_key, out_key])
    except ValueError:
        return None
    if common == gov_key:
        return (
            "output path must stay outside the governance source directory "
            "(.governance/)")
    if os.path.isdir(out_real):
        return "output path is a directory"
    return None


def _run_verify(package_path, gov_dir, fmt):
    try:
        raw = Path(package_path).read_bytes()
        package = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        report = {
            "schema": VERIFY_SCHEMA,
            "status": "invalid_package",
            "reason": "unreadable_or_invalid_json",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "checksum_manifest": {"ok": False, "issues": []},
            "counts": {
                "records_checked": 0, "records_passed": 0,
                "records_failed": 0, "objects_checked": 0,
                "objects_passed": 0, "objects_failed": 0,
                "mismatches": 0, "missing": 0,
            },
            "mismatches": [],
            "missing": [],
            "objects": [],
        }
        _emit_payload(report, fmt)
        sys.exit(2)
    report = verify_package(package, gov_dir, raw_bytes=raw)
    _emit_payload(report, fmt)
    sys.exit(0 if report.get("status") == "ok" else 2)


def add_arguments(parser):
    """Register the subcommand's arguments (single source for engine+tests)."""
    parser.add_argument(
        "--output", default=None, metavar="PATH",
        help="Write the handoff package JSON to PATH (must be outside "
             ".governance/; default: stdout, zero writes).")
    parser.add_argument(
        "--verify", default=None, metavar="PACKAGE",
        help="Read-only verification of an existing handoff package against "
             "the current governance root (status ok -> exit 0, mismatch or "
             "invalid -> exit 2).")
    parser.add_argument(
        "--recent-decisions", type=int, default=DEFAULT_RECENT_DECISIONS,
        dest="recent_decisions", metavar="N",
        help="Number of recent DEC rows to export (default %d, range 0..%d)."
             % (DEFAULT_RECENT_DECISIONS, MAX_RECENT_DECISIONS))
    parser.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="JSON package/report (default) or concise text summary.")


def cmd_handoff_export(args):
    """CLI handler wired into registry.py's command table."""
    fmt = getattr(args, "format", "json") or "json"
    from resolve_entry import resolve_host_root
    host_root = getattr(args, "_validated_host_root", None)
    if host_root is None:
        host_root = resolve_host_root(getattr(args, "project_root", None))
    if host_root is None:
        payload = {
            "schema": PACKAGE_SCHEMA,
            "status": "host_root_unavailable",
            "message": "无法解析宿主项目根：未获得可用项目根。",
            "remedy": "用 --project-root <目录> 指定包含 .governance/ 的项目根后重试。",
        }
        _emit_payload(payload, fmt)
        sys.exit(1)
    root = Path(host_root)
    gov_dir = root / ".governance"

    verify_path = getattr(args, "verify", None)
    if verify_path:
        _run_verify(verify_path, gov_dir, fmt)
        return

    limit = getattr(args, "recent_decisions", DEFAULT_RECENT_DECISIONS)
    if limit is None:
        limit = DEFAULT_RECENT_DECISIONS
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = -1
    if limit < 0 or limit > MAX_RECENT_DECISIONS:
        payload = {
            "schema": PACKAGE_SCHEMA,
            "status": "invalid_arguments",
            "reason": "recent_decisions must be between 0 and %d"
                      % MAX_RECENT_DECISIONS,
        }
        _emit_payload(payload, fmt)
        sys.exit(2)

    output = getattr(args, "output", None)
    if output:
        rejected = _output_path_rejection(output, gov_dir)
        if rejected:
            payload = {
                "schema": PACKAGE_SCHEMA,
                "status": "output_path_rejected",
                "reason": rejected,
                "remedy": "choose --output outside .governance/ or omit it "
                          "to write the package to stdout",
            }
            _emit_payload(payload, fmt)
            sys.exit(2)

    payload = build_export_payload(root, gov_dir, recent_decisions=limit)
    export_status = payload.get("status")
    exit_code = 0 if export_status in ("ok", "governance_missing") else 2
    if output:
        try:
            data = canonical_package_bytes(payload)
            out_path = Path(output)
            if out_path.parent and not out_path.parent.exists():
                out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as handle:
                handle.write(data)
        except OSError as exc:
            error_payload = {
                "schema": WRITE_SCHEMA,
                "status": "write_failed",
                "error": "%s: %s" % (type(exc).__name__, exc),
            }
            _emit_payload(error_payload, fmt)
            sys.exit(1)
        counts = ((payload.get("checksums") or {}).get("counts") or {})
        receipt = {
            "schema": WRITE_SCHEMA,
            "status": export_status,
            "output": str(output),
            "bytes": len(data),
            "package_sha256": payload.get("package_sha256"),
            "file_sha256": hashlib.sha256(data).hexdigest(),
            "records": counts.get("records", 0),
            "immutable_objects": (
                (payload.get("immutable_objects") or {}).get("total", 0)),
            "degraded": export_status != "ok",
        }
        if export_status == "degraded":
            receipt["degraded_reasons"] = payload.get("degraded_reasons") or []
        _emit_payload(receipt, fmt)
        sys.exit(exit_code)
    _emit_payload(payload, fmt)
    sys.exit(exit_code)
