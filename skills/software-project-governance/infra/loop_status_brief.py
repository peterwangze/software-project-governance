"""Optional compact ``loop status --brief`` — FEAT-146 (0.104.0 D3).

Read-only one-screen status: text (default) or compact JSON (``--json`` /
``--format json``), both bounded by 2,500 raw stdout bytes (LF and CRLF).
The default ``loop status`` output is untouched — ``--brief`` is purely
opt-in (DEC-576).

Contract (design §3):
* ``schema: loop-status-brief/1``; top-level ``status`` is
  ok|empty|governance_missing|invalid (the per-unit ``state`` stays in its
  own field).
* ``state`` closed mapping: completed|withdrawn|blocked|dormant|unverified
  from the runtime/validation status; active + last_review.gate == gate_id
  + gate_status == pending → in_review; other active → active.
* ``report`` comes from the review receipt header only (``- report:`` /
  ``- report_sha256:``), length-limited, path-safe (no traversal / outside
  root), never the report body.
* ``pending_decisions`` is the structured pending-questions summary (no
  question text).
* ``bytes`` is the final body's UTF-8 byte count (no trailing newline, LF
  normalised), computed by fixed-point iteration.
* Deterministic over-budget trim order: next_action 300→120→60 chars →
  pending_decisions to {state,total,blocking} → drop report.sha256 /
  oldest_first_seen → drop blockers from the tail (omission count) →
  minimal payload with byte-aware caps on every string field.
* Governance directory missing short-circuits before ``loop_state``
  (status governance_missing, exit 0), ahead of unknown-unit/empty.

Unit selection uses the ``loop_state`` units (flow units) only — plan-only
synthetic rows from the bootstrap active index are not selectable here;
without a flow unit the brief reports ``empty`` (use ``loop status --json``
for the full report).

Boundary: stdlib-only at import time; no ``__main__`` entry; zero writes,
zero locks, zero index refresh (read-only ``status_index`` via the shared
leaf).  ``loop_workflow`` fetches ``loop_state`` once and applies
``--release-scope`` before calling in.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from bootstrap_compact_index import clip_bytes, format_index_line
import index_status_view

STATUS_SCHEMA = "loop-status-brief/1"
MAX_BRIEF_BYTES = 2500
GOVERNANCE_MISSING_DETAIL = "governance-bootstrap --format json"
EMPTY_MESSAGE = "No work units recorded. Start a unit with loop start."
MAX_BLOCKERS = 8
MAX_BLOCKER_CHARS = 80
NEXT_ACTION_CHARS = 300
MAX_ISSUES = 3
INDEX_STATUS_MAX_BUDGET_MS = 500

_REPORT_LINE_RE = re.compile(r"^- report:\s*(.+?)\s*$", re.MULTILINE)
_REPORT_SHA_RE = re.compile(r"^- report_sha256:\s*([0-9a-f]{64})\s*$", re.MULTILINE)
_RECEIPT_HEADER_LIMIT = 4096
_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:/")


def json_requested(args):
    """True when ``--json`` or global ``--format json`` selected the JSON face."""
    if getattr(args, "json", False):
        return True
    return getattr(args, "format", None) == "json"


def _clip_chars(value, limit):
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    return text[:limit] + "…"


def _append_note(notes, text):
    if text not in notes:
        notes.append(text)


def _add_note(payload, text):
    notes = payload.get("notes")
    if not isinstance(notes, list):
        notes = []
        payload["notes"] = notes
    if text not in notes:
        notes.append(text)


def _replace_note(payload, prefix, text):
    notes = payload.get("notes")
    if not isinstance(notes, list):
        notes = []
        payload["notes"] = notes
    for index, note in enumerate(notes):
        if isinstance(note, str) and note.startswith(prefix):
            notes[index] = text
            return
    notes.append(text)


# ── unit selection ──────────────────────────────────────────────────────────


def match_unit(units, unit_id):
    """Exact flow_unit_id match, then exact task_id match; None otherwise."""
    for unit in units or []:
        if isinstance(unit, dict) and unit.get("flow_unit_id") == unit_id:
            return unit
    for unit in units or []:
        if isinstance(unit, dict) and unit.get("task_id") == unit_id:
            return unit
    return None


def _session_tasks(root):
    try:
        from governance_readers import registered_lock_tasks
        tasks = registered_lock_tasks(root)
    except Exception:
        return set()
    return set(tasks) if tasks is not None else set()


def _plan_info_for_selection(root):
    try:
        import governance_progress
        return governance_progress.scan_plan_tracker(
            Path(root) / ".governance" / "plan-tracker.md")
    except Exception:
        return {"by_id": {}, "tasks": []}


def _needs_verdict(unit, plan_info):
    if (unit.get("blockers") or unit.get("return_to")
            or unit.get("fuse_tripped")):
        return True
    if unit.get("gate_status") in ("failed", "blocked", "escalated",
                                   "unverified"):
        return True
    by_id = plan_info.get("by_id") or {}
    row = by_id.get(unit.get("task_id")) or by_id.get(unit.get("flow_unit_id"))
    if row is not None:
        try:
            import governance_progress
            if governance_progress._is_plan_blocked(row.get("status")):
                return True
        except Exception:
            pass
    return False


def select_unit(root, report):
    """Session-bound → needs_verdict active → first active → first unit."""
    units = [unit for unit in (report.get("units") or [])
             if isinstance(unit, dict)]
    if not units:
        return None
    session_tasks = _session_tasks(root)
    if session_tasks:
        for unit in units:
            if (unit.get("flow_unit_id") in session_tasks
                    or unit.get("task_id") in session_tasks):
                return unit
    active = [unit for unit in units
              if unit.get("runtime_status") == "active"]
    if active:
        plan_info = _plan_info_for_selection(root)
        for unit in active:
            if _needs_verdict(unit, plan_info):
                return unit
        return active[0]
    return units[0]


# ── payload fields ──────────────────────────────────────────────────────────


def _unit_state(unit):
    runtime = unit.get("runtime_status")
    if runtime in ("completed", "withdrawn", "blocked", "dormant",
                   "unverified"):
        return runtime
    if runtime == "active":
        review = unit.get("last_review")
        review = review if isinstance(review, dict) else {}
        if (review.get("gate") == unit.get("gate_id")
                and unit.get("gate_status") == "pending"):
            return "in_review"
        return "active"
    return "unverified"


def _sanitize_report_path(raw, root):
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return None
    root_path = Path(root)
    try:
        root_resolved = root_path.resolve()
    except (OSError, RuntimeError):
        return None
    if _ABS_DRIVE_RE.match(text) or text.startswith("/"):
        try:
            resolved = Path(str(raw).strip()).resolve()
            rel = resolved.relative_to(root_resolved).as_posix()
        except (OSError, RuntimeError, ValueError):
            return None
    else:
        parts = [part for part in text.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            return None
        try:
            resolved = (root_path / Path(*parts)).resolve()
            rel = resolved.relative_to(root_resolved).as_posix()
        except (OSError, RuntimeError, ValueError):
            return None
    if not rel or rel == ".":
        return None
    return clip_bytes(rel, 160)


def _parse_receipt_report(root, gov_dir, last_review):
    """Read only the review receipt header (length-limited, path-safe)."""
    if not isinstance(last_review, dict):
        return None, None
    ref = last_review.get("evidence_ref")
    if not isinstance(ref, str) or not ref.strip():
        return None, None
    normalized = ref.strip().replace("\\", "/")
    if normalized.startswith(".governance/"):
        normalized = normalized[len(".governance/"):]
    if ("/" in normalized or not normalized.startswith("review-")
            or not normalized.endswith(".md") or normalized in (".", "..")):
        return None, "review receipt path rejected"
    receipt = Path(gov_dir) / normalized
    try:
        if receipt.resolve().parent != Path(gov_dir).resolve():
            return None, "review receipt path rejected"
        with receipt.open(encoding="utf-8", errors="replace") as stream:
            head = stream.read(_RECEIPT_HEADER_LIMIT)
    except (OSError, RuntimeError, ValueError):
        return None, "review receipt header unavailable"
    match_path = _REPORT_LINE_RE.search(head)
    match_sha = _REPORT_SHA_RE.search(head)
    if not match_path:
        return None, "review receipt has no report path"
    path = _sanitize_report_path(match_path.group(1), root)
    if path is None:
        return None, "review report path rejected"
    sha = match_sha.group(1) if match_sha else None
    return {"path": path, "sha256": sha}, None


def _pending_summary(root):
    try:
        from checks.question_checks import pending_questions_summary
        raw = pending_questions_summary(root)
    except Exception:
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    oldest = raw.get("oldest_first_seen")
    return {
        "state": str(raw.get("state") or "unavailable"),
        "total": int(raw.get("total") or 0),
        "blocking": int(raw.get("blocking") or 0),
        "blocking_ids": [str(item) for item in (raw.get("blocking_ids") or [])][:3],
        "oldest_first_seen": (str(oldest)[:40] if oldest else None),
    }


def _index_face(gov_dir):
    return index_status_view.index_section(
        gov_dir, INDEX_STATUS_MAX_BUDGET_MS,
        max_budget_ms=INDEX_STATUS_MAX_BUDGET_MS)


def _build_ok_payload(root, report, unit):
    gov_dir = Path(root) / ".governance"
    units = report.get("units") or []
    try:
        from task_row_mutations import status_task_row_hints
        unit_view = status_task_row_hints(root, dict(unit), units)
    except Exception:
        unit_view = dict(unit)
    unit_id = str(unit_view.get("flow_unit_id") or "")
    task_id = str(unit_view.get("task_id") or unit_id)
    gate = unit_view.get("gate_id") or None
    last_review = unit_view.get("last_review")
    last_review = last_review if isinstance(last_review, dict) else {}
    round_value = last_review.get("iteration")
    if not isinstance(round_value, int) or isinstance(round_value, bool):
        loop_count = unit_view.get("loop_count")
        round_value = (loop_count if isinstance(loop_count, int)
                       and not isinstance(loop_count, bool) else 0)
    verdict = None
    for candidate in (last_review.get("result"),
                      unit_view.get("last_gate_result")):
        if isinstance(candidate, str) and candidate:
            verdict = candidate
            break
    phase = unit_view.get("agent_phase") or None
    state = _unit_state(unit_view)
    notes = []
    truncated = False
    blockers_raw = []
    for source in (unit_view.get("blockers") or [],
                   unit_view.get("waiting_on") or [],
                   unit_view.get("open_children") or []):
        for value in source:
            if value is None:
                continue
            blockers_raw.append(str(value))
    blockers = []
    for value in blockers_raw[:MAX_BLOCKERS]:
        clipped = _clip_chars(value, MAX_BLOCKER_CHARS)
        if clipped != " ".join(value.split()):
            truncated = True
            _append_note(notes, "blocker clipped to %d chars" % MAX_BLOCKER_CHARS)
        blockers.append(clipped)
    if len(blockers_raw) > MAX_BLOCKERS:
        truncated = True
        _append_note(notes, "blockers capped to %d; %d omitted"
                     % (MAX_BLOCKERS, len(blockers_raw) - MAX_BLOCKERS))
    report_obj, report_note = _parse_receipt_report(root, gov_dir, last_review)
    if report_note:
        _append_note(notes, report_note)
    next_raw = " ".join(str(unit_view.get("next_action") or "").split())
    next_action = _clip_chars(next_raw, NEXT_ACTION_CHARS)
    if next_action != next_raw:
        truncated = True
        _append_note(notes, "next_action clipped to %d chars" % NEXT_ACTION_CHARS)
    payload = {
        "schema": STATUS_SCHEMA,
        "status": "ok",
        "unit": unit_id,
        "task": task_id,
        "gate": gate,
        "round": round_value,
        "state": state,
        "phase": phase,
        "verdict": verdict,
        "unresolved_blockers": len(blockers_raw),
        "report": report_obj,
        "blockers": blockers,
        "pending_decisions": _pending_summary(Path(root)),
        "next_action": next_action,
        "detail": "loop status --unit %s --json" % unit_id,
        "index": _index_face(gov_dir),
        "bytes": 0,
        "truncated": truncated,
    }
    if notes:
        payload["notes"] = notes
    return payload


def _build_empty_payload(root, report):
    gov_dir = Path(root) / ".governance"
    message = (report.get("scope_message") or report.get("message")
               or EMPTY_MESSAGE)
    clipped = _clip_chars(message, 200)
    payload = {
        "schema": STATUS_SCHEMA,
        "status": "empty",
        "message": clipped,
        "index": _index_face(gov_dir),
        "bytes": 0,
        "truncated": clipped != " ".join(str(message).split()),
    }
    if payload["truncated"]:
        payload["notes"] = ["message clipped to 200 chars"]
    return payload


def _build_invalid_payload(root, report):
    gov_dir = Path(root) / ".governance"
    message_raw = report.get("message") or "Invalid loop runtime."
    message = _clip_chars(message_raw, 200)
    truncated = message != " ".join(str(message_raw).split())
    notes = []
    if truncated:
        notes.append("message clipped to 200 chars")
    issues_raw = [str(item) for item in (report.get("issues") or [])
                  if item is not None]
    issues = [_clip_chars(item, 120) for item in issues_raw[:MAX_ISSUES]]
    if len(issues_raw) > MAX_ISSUES:
        truncated = True
        notes.append("issues capped to %d; %d omitted"
                     % (MAX_ISSUES, len(issues_raw) - MAX_ISSUES))
    payload = {
        "schema": STATUS_SCHEMA,
        "status": "invalid",
        "message": message,
        "issues": issues,
        "index": _index_face(gov_dir),
        "bytes": 0,
        "truncated": truncated,
    }
    if notes:
        payload["notes"] = notes
    return payload


# ── byte budget (2,500 raw stdout bytes, LF + CRLF) ─────────────────────────


def _render_text(payload):
    status = payload.get("status")
    index_line = format_index_line(payload.get("index"))
    bytes_value = payload.get("bytes", 0)
    if status == "ok" and "unit" in payload:
        report = payload.get("report")
        if isinstance(report, dict) and report.get("path"):
            sha = report.get("sha256")
            if sha:
                report_text = "%s (sha256 %s…)" % (report["path"], sha[:12])
            else:
                report_text = "%s (sha256 none)" % report["path"]
        else:
            report_text = "none"
        verdict = payload.get("verdict")
        line2 = "verdict: %s (unresolved_blockers=%s)" % (
            verdict if verdict else "none", payload.get("unresolved_blockers", 0))
        if "report" in payload:
            line2 += "   report: %s" % report_text
        lines = [
            "unit: %s   task: %s   gate: %s   round: R%s   state: %s" % (
                payload.get("unit") or "-", payload.get("task") or "-",
                payload.get("gate") or "-", payload.get("round", 0),
                payload.get("state") or "-"),
            line2,
        ]
        if "blockers" in payload:
            blockers = payload.get("blockers") or []
            lines.append("blockers: %s" % (
                ", ".join(str(item) for item in blockers) if blockers else "none"))
        pending = payload.get("pending_decisions")
        if isinstance(pending, dict):
            lines.append("pending decisions: total %s (blocking %s, state %s)" % (
                pending.get("total", 0), pending.get("blocking", 0),
                pending.get("state", "unknown")))
        if "next_action" in payload:
            lines.append("next: %s" % (payload.get("next_action") or "none"))
        lines.append("detail: %s   %s   bytes: %s" % (
            payload.get("detail") or "-", index_line, bytes_value))
        return "\n".join(lines)
    if status == "governance_missing":
        return "\n".join([
            "status: governance_missing",
            "message: %s" % (payload.get("message") or ""),
            "remedy: %s" % (payload.get("remedy") or ""),
            "detail: %s" % (payload.get("detail") or GOVERNANCE_MISSING_DETAIL),
            index_line,
            "bytes: %s" % bytes_value,
        ])
    if status == "empty":
        return "\n".join([
            "status: empty",
            "message: %s" % (payload.get("message") or ""),
            index_line,
            "bytes: %s" % bytes_value,
        ])
    lines = ["status: %s" % (status or "unknown")]
    if payload.get("message") is not None:
        lines.append("message: %s" % payload["message"])
    for issue in payload.get("issues") or []:
        lines.append("issue: %s" % issue)
    if payload.get("remedy") is not None:
        lines.append("remedy: %s" % payload["remedy"])
    if payload.get("detail") is not None:
        lines.append("detail: %s" % payload["detail"])
    lines.append(index_line)
    lines.append("bytes: %s" % bytes_value)
    return "\n".join(lines)


def render_payload(payload, json_mode=False):
    if json_mode:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return _render_text(payload)


def _stdout_bytes(body, json_mode):
    data = len(body.encode("utf-8"))
    if json_mode:
        # print() adds "\n": Windows CRLF reserves 2 bytes, POSIX LF 1.
        return data + 2
    # Internal N newlines expand to CRLF (+N bytes) and print() adds CRLF
    # (2 bytes): raw stdout = body_lf + N + 2.
    return data + body.count("\n") + 2


def _render_fixed_point(payload, json_mode):
    """Render until payload['bytes'] equals the body's UTF-8 byte length."""
    payload["bytes"] = 0
    body = render_payload(payload, json_mode)
    for _ in range(5):
        size = len(body.encode("utf-8"))
        if payload.get("bytes") == size:
            return body
        payload["bytes"] = size
        body = render_payload(payload, json_mode)
    size = len(body.encode("utf-8"))
    if payload.get("bytes") != size:
        payload["bytes"] = size
        body = render_payload(payload, json_mode)
    return body


# ── deterministic trim stages ───────────────────────────────────────────────


def _trim_next(payload, limit):
    value = payload.get("next_action")
    if not isinstance(value, str):
        return payload
    clipped = _clip_chars(value, limit)
    if clipped != value:
        payload["next_action"] = clipped
        payload["truncated"] = True
        _replace_note(payload, "next_action clipped",
                      "next_action clipped to %d chars" % limit)
    return payload


def _stage_pending_min(payload):
    pending = payload.get("pending_decisions")
    if isinstance(pending, dict):
        reduced = {key: pending[key] for key in ("state", "total", "blocking")
                   if key in pending}
        if reduced != pending:
            payload["pending_decisions"] = reduced
            payload["truncated"] = True
            _add_note(payload, "pending_decisions reduced to state, total and blocking")
    return payload


def _stage_report_trim(payload):
    dropped = []
    report = payload.get("report")
    if isinstance(report, dict) and "sha256" in report:
        report.pop("sha256", None)
        dropped.append("report.sha256")
    pending = payload.get("pending_decisions")
    if isinstance(pending, dict) and "oldest_first_seen" in pending:
        pending.pop("oldest_first_seen", None)
        dropped.append("oldest_first_seen")
    if dropped:
        payload["truncated"] = True
        _add_note(payload, " / ".join(dropped) + " dropped")
    return payload


def _drop_blocker(payload, state):
    blockers = payload.get("blockers")
    if not isinstance(blockers, list) or not blockers:
        return payload
    blockers.pop()
    omitted = max(0, int(state.get("total") or 0) - len(blockers))
    payload["truncated"] = True
    _replace_note(payload, "blockers truncated",
                  "blockers truncated to %d; %d omitted" % (len(blockers), omitted))
    return payload


def _stage_special_trim(payload):
    for key, limit in (("message", 120), ("remedy", 120)):
        value = payload.get(key)
        if isinstance(value, str):
            clipped = _clip_chars(value, limit)
            if clipped != value:
                payload[key] = clipped
                payload["truncated"] = True
                _add_note(payload, "%s clipped to %d chars" % (key, limit))
    issues = payload.get("issues")
    if isinstance(issues, list) and len(issues) > 2:
        payload["issues"] = issues[:2]
        payload["truncated"] = True
        _add_note(payload, "issues capped to 2")
    return payload


def _minimal_payload(payload):
    status = payload.get("status")
    minimal = {
        "schema": STATUS_SCHEMA,
        "status": clip_bytes(status, 32) if status else "unknown",
    }
    if payload.get("unit") is not None:
        for key in ("unit", "task", "gate", "state", "verdict", "phase"):
            if payload.get(key) is not None:
                minimal[key] = clip_bytes(payload[key], 32)
        minimal["round"] = payload.get("round", 0)
        minimal["unresolved_blockers"] = payload.get("unresolved_blockers", 0)
        if payload.get("next_action") is not None:
            minimal["next_action"] = clip_bytes(payload["next_action"], 60)
        detail = payload.get("detail")
        if isinstance(detail, str) and len(detail.encode("utf-8")) <= 64:
            minimal["detail"] = detail
        else:
            minimal["detail"] = "loop status --json"
        index = payload.get("index") if isinstance(payload.get("index"), dict) else {}
        minimal["index"] = {
            "status": clip_bytes(index.get("status") or "unknown", 32)}
    else:
        if payload.get("message") is not None:
            minimal["message"] = clip_bytes(payload["message"], 120)
        if payload.get("remedy") is not None:
            minimal["remedy"] = clip_bytes(payload["remedy"], 120)
        if payload.get("issues"):
            minimal["issues"] = [clip_bytes(item, 80)
                                 for item in payload["issues"][:2]]
        if payload.get("detail") is not None:
            minimal["detail"] = clip_bytes(payload["detail"], 64)
        index = payload.get("index") if isinstance(payload.get("index"), dict) else {}
        minimal["index"] = {
            "status": clip_bytes(index.get("status") or "unknown", 32)}
    minimal["bytes"] = payload.get("bytes", 0)
    minimal["truncated"] = True
    return minimal


def _fit(payload, json_mode):
    if payload.get("status") == "ok" and "unit" in payload:
        blocker_state = {"total": len(payload.get("blockers") or [])}
        stages = [
            lambda item: _trim_next(item, 120),
            lambda item: _trim_next(item, 60),
            _stage_pending_min,
            _stage_report_trim,
        ] + [lambda item: _drop_blocker(item, blocker_state)
             for _ in range(MAX_BLOCKERS)] + [_minimal_payload]
    else:
        stages = [_stage_special_trim, _minimal_payload]
    body = ""
    for stage in [None] + stages:
        if stage is not None:
            payload = stage(payload)
        body = _render_fixed_point(payload, json_mode)
        if _stdout_bytes(body, json_mode) <= MAX_BRIEF_BYTES:
            return payload
    return payload


def build_governance_missing_brief(root=None, *, json_mode=False):
    """Structured governance-missing brief (short-circuits before loop_state)."""
    payload = {
        "schema": STATUS_SCHEMA,
        "status": "governance_missing",
        "message": index_status_view.GOVERNANCE_MISSING_MESSAGE,
        "remedy": index_status_view.GOVERNANCE_MISSING_REMEDY,
        "detail": GOVERNANCE_MISSING_DETAIL,
        "index": index_status_view.map_index_status(
            {"status": "governance_missing"}),
        "bytes": 0,
        "truncated": False,
    }
    return _fit(payload, json_mode)


def build_status_brief(root, report, *, selected=None, json_mode=False):
    """Build the fitted brief payload for an already-fetched loop_state view."""
    report = report if isinstance(report, dict) else {}
    if report.get("state") == "invalid":
        payload = _build_invalid_payload(root, report)
        return _fit(payload, json_mode)
    unit = selected
    if unit is None:
        if not (report.get("units") or []):
            return _fit(_build_empty_payload(root, report), json_mode)
        unit = select_unit(root, report)
        if unit is None:
            return _fit(_build_empty_payload(root, report), json_mode)
    payload = _build_ok_payload(root, report, unit)
    return _fit(payload, json_mode)


def format_payload(payload, json_mode=False):
    """Render a fitted payload for stdout (no trailing newline)."""
    return render_payload(payload, json_mode)
