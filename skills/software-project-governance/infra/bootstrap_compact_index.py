"""Compact active-unit index for bootstrap — FEAT-146 (0.104.0 D3).

Builds the bootstrap ``active_index`` face from the SAME source projection
as the D4 progress surface (``governance_progress.active_unit_entries``):
flow-unit-runtime.json units whose gate status is not terminal ∪
plan-tracker.md active task rows ∪ session-bound units (agent-locks.json
active_tasks).  Rows are byte-aware clipped, sorted session → needs_verdict
→ priority → source order, and carry a compact pointer template
(``loop status --unit <id> --json``) instead of per-row pointer text.

Over the 8 KB payload budget the staged, disclosed algorithm is (design
§1.3): compress pending-verdict rows to id+title (+compact/needs_verdict/
session markers) with ``compressed: true``; drop non-session/non-verdict
rows from the tail; drop non-session pending-verdict rows (session units
first, ``omitted_pending_verdict``); drop extra session rows keeping the
earliest (``omitted_session_count``); finally the caller's emergency clip
and :func:`minimal_payload`.  Every truncation path keeps ``total`` and
``truncated`` present and discloses ``read_entry`` / ``progress_entry``.

Boundary: stdlib-only at import time; no ``__main__`` entry; read-only
(zero writes, zero subprocesses, zero index builds — index status is the
caller's separate read-only call).
"""

from __future__ import annotations

import json

POINTER_TEMPLATE = "loop status --unit <id> --json"
READ_ENTRY = "loop status --json"
PROGRESS_ENTRY = "governance-progress --format json"

DEFINITION = (
    "active = flow-unit-runtime.json units with non-terminal gate status"
    " ∪ plan-tracker.md active task rows (no anchored op) ∪ session-bound"
    " units (agent-locks.json active_tasks)")

#: Byte-aware per-field caps (design §1.3).
ID_LIMIT = 40
TASK_LIMIT = 40
TITLE_LIMIT = 48
STATUS_LIMIT = 24
PHASE_LIMIT = 24
GATE_LIMIT = 24
BLOCKER_LIMIT = 32
VERDICT_LIMIT = 24
MAX_BLOCKERS = 2
MAX_TEXT_ROWS = 8

_CLIP_NOTES = {
    "compressed": "active_index pending-verdict rows compressed to id+title",
    "truncated": "active_index rows truncated to budget (tail rows omitted)",
    "verdict_omitted": (
        "active_index session units prioritized; pending-verdict rows "
        "truncated to budget; use loop status --json / "
        "governance-progress --format json"),
    "session_omitted": (
        "active_index extra session rows omitted; omitted_session_count "
        "disclosed"),
}


def clip_bytes(value, limit):
    """Single-line clip whose UTF-8 byte length (ellipsis included) ≤ limit."""
    text = " ".join(str(value or "").split())
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    if limit <= 0:
        return ""
    ellipsis = "…"
    ellipsis_bytes = len(ellipsis.encode("utf-8"))
    if limit < ellipsis_bytes:
        return ""
    budget = limit - ellipsis_bytes
    trimmed = data[:budget]
    while trimmed:
        try:
            return trimmed.decode("utf-8") + ellipsis
        except UnicodeDecodeError:
            trimmed = trimmed[:-1]
    return ellipsis if limit >= ellipsis_bytes else ""


def payload_bytes(payload):
    """Compact serialized UTF-8 size (the 8 KB promise's unit)."""
    return len(json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _last_review_result(record):
    history = record.get("gate_history") or []
    if history and isinstance(history[-1], dict):
        result = history[-1].get("result")
        if isinstance(result, str) and result:
            return result
    raw = record.get("_raw")
    if isinstance(raw, dict):
        loop = raw.get("loop_state")
        if isinstance(loop, dict):
            result = loop.get("last_gate_result")
            if isinstance(result, str) and result:
                return result
        gate = raw.get("gate_state")
        if isinstance(gate, dict):
            result = gate.get("last_result")
            if isinstance(result, str) and result:
                return result
    return None


def row_from_entry(entry):
    """Project one active entry into the compact row shape (design §1.3)."""
    record = entry["record"]
    row = {"id": clip_bytes(record["id"], ID_LIMIT)}
    task_id = record.get("task_id")
    if task_id and task_id != record["id"]:
        row["task"] = clip_bytes(task_id, TASK_LIMIT)
    row["title"] = clip_bytes(record.get("title") or "", TITLE_LIMIT)
    row["status"] = clip_bytes(record.get("runtime_status") or "unknown",
                               STATUS_LIMIT)
    phase = record.get("phase")
    row["phase"] = clip_bytes(phase, PHASE_LIMIT) if phase else None
    gate_id = record.get("gate_id")
    if gate_id:
        row["gate"] = clip_bytes(
            "%s:%s" % (gate_id, record.get("gate_status") or "unknown"),
            GATE_LIMIT)
    else:
        row["gate"] = None
    merged = []
    for source in (record.get("blockers") or [], entry.get("waiting") or [],
                   entry.get("open_children") or []):
        for value in source:
            text = clip_bytes(value, BLOCKER_LIMIT)
            if text:
                merged.append(text)
    row["blockers"] = merged[:MAX_BLOCKERS]
    if len(merged) > MAX_BLOCKERS:
        row["blockers_more"] = len(merged) - MAX_BLOCKERS
    verdict = _last_review_result(record)
    if verdict:
        row["verdict"] = clip_bytes(verdict, VERDICT_LIMIT)
    if entry.get("session"):
        row["session"] = True
    if entry.get("flags", {}).get("needs_verdict"):
        row["needs_verdict"] = True
    return row


def active_index_section(root, gov_dir=None, *, governance_missing=False,
                         check=None):
    """Build the full ``active_index`` face from lightweight source projections."""
    section = {
        "state": "governance_missing" if governance_missing else "ok",
        "definition": DEFINITION,
        "total": 0,
        "shown": 0,
        "omitted": 0,
        "truncated": False,
        "compressed": False,
        "items": [],
        "pointer_template": POINTER_TEMPLATE,
    }
    if governance_missing:
        return section
    import governance_progress
    projection = governance_progress.active_unit_entries(
        root, gov_dir, check=check)
    entries = projection.get("entries") or []
    items = [row_from_entry(entry) for entry in entries]
    section["items"] = items
    section["total"] = len(items)
    section["shown"] = len(items)
    if any(entry["record"].get("_raw") is None for entry in entries):
        # Design-review R0 P3: plan-only synthetic rows have no flow unit, so
        # the pointer template only resolves flow-unit rows.
        section["pointer_note"] = (
            "pointer_template resolves flow-unit rows; plan-only rows: "
            "loop status --json")
    return section


# ── staged budget enforcement (steps 2–5; step 1/6 live in the caller) ──────


def _is_session(item):
    return isinstance(item, dict) and bool(item.get("session"))


def _is_verdict(item):
    return isinstance(item, dict) and bool(item.get("needs_verdict"))


def _refresh_counts(section):
    items = section.get("items") or []
    total = int(section.get("total") or 0)
    section["shown"] = len(items)
    section["omitted"] = max(0, total - len(items))
    section["truncated"] = bool(section["omitted"])
    if section["truncated"]:
        section["read_entry"] = READ_ENTRY
        section["progress_entry"] = PROGRESS_ENTRY


def compress_needs_verdict_rows(section):
    """Step 2: pending-verdict rows → ``{id,title,compact,needs_verdict}``."""
    changed = False
    for item in section.get("items") or []:
        if not isinstance(item, dict) or not _is_verdict(item):
            continue
        if item.get("compact"):
            continue
        compact = {
            "id": item.get("id"),
            "title": item.get("title", ""),
            "compact": True,
            "needs_verdict": True,
        }
        if item.get("session"):
            compact["session"] = True
        item.clear()
        item.update(compact)
        changed = True
    if changed:
        section["compressed"] = True
    return changed


def _drop_tail(section, over, predicate):
    items = section["items"]
    dropped = []
    while items and over():
        index = None
        for position in range(len(items) - 1, -1, -1):
            if predicate(items[position]):
                index = position
                break
        if index is None:
            break
        dropped.append(items.pop(index))
        # Refresh counts inside the loop so the disclosure fields
        # (truncated/omitted/read_entry/progress_entry) are part of the
        # measured payload while deciding whether to drop more rows.
        _refresh_counts(section)
    return dropped


def _drop_extra_session_rows(section, over):
    items = section["items"]
    dropped = 0
    while over():
        positions = [pos for pos, item in enumerate(items) if _is_session(item)]
        if len(positions) <= 1:
            break
        items.pop(positions[-1])
        dropped += 1
    if dropped:
        section["omitted_session_count"] = int(
            section.get("omitted_session_count") or 0) + dropped
        _refresh_counts(section)
    return dropped


def _note(payload, disclose, text):
    if disclose is not None:
        disclose(text)
        return
    notes = payload.get("notes")
    if not isinstance(notes, list):
        notes = []
        payload["notes"] = notes
    if text not in notes:
        notes.append(text)


def _drop_stage(payload, section, limit, predicate, note_text, disclose):
    """Disclose the stage's note first, then drop matching tail rows to fit.

    Adding the disclosure itself costs bytes, so the note is included in the
    measured payload while dropping; if nothing was droppable the tentative
    note is removed again (a cut is never disclosed when nothing was cut).
    """
    notes = payload.get("notes")
    already = isinstance(notes, list) and note_text in notes
    added = False
    if note_text and not already:
        _note(payload, disclose, note_text)
        added = True
    dropped = _drop_tail(
        section, lambda: payload_bytes(payload) > limit, predicate)
    if not dropped and added:
        notes_now = payload.get("notes")
        if isinstance(notes_now, list) and note_text in notes_now:
            notes_now.remove(note_text)
        if not payload.get("notes"):
            payload.pop("notes", None)
    return dropped


def enforce_active_index_budget(payload, limit, disclose=None):
    """Steps 2–5 over the payload's ``active_index`` section (in place)."""
    section = payload.get("active_index")
    if not isinstance(section, dict):
        return payload

    def over():
        return payload_bytes(payload) > limit

    if not over():
        return payload
    if compress_needs_verdict_rows(section):
        _note(payload, disclose, _CLIP_NOTES["compressed"])
    if not over():
        return payload

    # Step 3: drop non-session, non-verdict rows from the tail.
    _drop_stage(
        payload, section, limit,
        lambda item: not _is_session(item) and not _is_verdict(item),
        _CLIP_NOTES["truncated"], disclose)
    if not over():
        return payload

    # Step 4: session units stay; non-session pending-verdict rows drop.
    dropped = _drop_stage(
        payload, section, limit,
        lambda item: not _is_session(item) and _is_verdict(item),
        _CLIP_NOTES["verdict_omitted"], disclose)
    if dropped:
        section["omitted_pending_verdict"] = int(
            section.get("omitted_pending_verdict") or 0) + sum(
                1 for item in dropped if _is_verdict(item))
        _refresh_counts(section)
    while over():
        extra = _drop_tail(
            section, over,
            lambda item: not _is_session(item) and _is_verdict(item))
        if not extra:
            break
        section["omitted_pending_verdict"] = int(
            section.get("omitted_pending_verdict") or 0) + sum(
                1 for item in extra if _is_verdict(item))
        _refresh_counts(section)
    if not over():
        return payload

    # Step 5: drop extra session rows (earliest session row kept).
    if _drop_extra_session_rows(section, over):
        _note(payload, disclose, _CLIP_NOTES["session_omitted"])
    while over():
        if not _drop_extra_session_rows(section, over):
            break
    return payload


# ── minimal projection (step 6) ─────────────────────────────────────────────


def _summary_keys():
    return ("state", "definition", "total", "shown", "omitted", "truncated",
            "compressed", "omitted_pending_verdict", "omitted_session_count",
            "read_entry", "progress_entry", "pointer_template",
            "pointer_note")


def minimal_payload(payload, limit):
    """Last-resort payload keeping the active_index summary and priority rows.

    Hard guarantee: returns a payload whose compact UTF-8 size is ≤ ``limit``
    whenever the fixed schema envelope itself fits.
    """
    minimal = {}
    for key in ("schema", "generated_at", "budget_ms", "profile",
                "materials_if_needed"):
        if key in payload:
            value = payload[key]
            minimal[key] = (clip_bytes(value, 80) if isinstance(value, str)
                            else value)
    minimal["truncated"] = True
    resolve = payload.get("resolve")
    if isinstance(resolve, dict):
        projected = {}
        for key in ("resolved_root_ok", "host_project_root", "active_version",
                    "scenario_hint"):
            if key in resolve:
                value = resolve[key]
                projected[key] = (clip_bytes(value, 200)
                                  if isinstance(value, str) else value)
        if projected:
            minimal["resolve"] = projected
    if isinstance(payload.get("governance"), dict):
        minimal["governance"] = dict(payload["governance"])
    if isinstance(payload.get("index"), dict):
        minimal["index"] = {
            key: payload["index"][key]
            for key in ("status", "index_exists", "pending_rebuild", "degraded",
                        "mode", "data_source", "index_used_for_data")
            if key in payload["index"]
        }
    section = payload.get("active_index")
    if isinstance(section, dict):
        summary = {}
        for key in _summary_keys():
            if key in section:
                summary[key] = section[key]
        summary["items"] = []
        items = [item for item in (section.get("items") or [])
                 if isinstance(item, dict)]
        total = int(section.get("total") or len(items))
        original_omitted_verdict = int(
            section.get("omitted_pending_verdict") or 0)
        original_omitted_session = int(
            section.get("omitted_session_count") or 0)
        dropped_verdict = 0
        dropped_session = 0
        minimal["active_index"] = summary
        priority_items = [item for item in items
                          if _is_session(item) or _is_verdict(item)]
        candidates = priority_items if priority_items else items
        for item in candidates:
            summary["items"].append(item)
            summary["shown"] = len(summary["items"])
            if payload_bytes(minimal) > limit:
                summary["items"].pop()
                if _is_session(item):
                    dropped_session += 1
                elif _is_verdict(item):
                    dropped_verdict += 1
                continue
        summary["shown"] = len(summary["items"])
        summary["omitted"] = max(0, total - summary["shown"])
        summary["truncated"] = bool(summary["omitted"]) or bool(
            section.get("truncated"))
        if summary["truncated"]:
            summary.setdefault("read_entry", READ_ENTRY)
            summary.setdefault("progress_entry", PROGRESS_ENTRY)
        if dropped_verdict:
            summary["omitted_pending_verdict"] = (
                original_omitted_verdict + dropped_verdict)
        if dropped_session:
            summary["omitted_session_count"] = (
                original_omitted_session + dropped_session)
        if not summary.get("omitted_pending_verdict"):
            summary.pop("omitted_pending_verdict", None)
        if not summary.get("omitted_session_count"):
            summary.pop("omitted_session_count", None)
    loops = payload.get("loops")
    if isinstance(loops, dict):
        minimal["loops"] = {"state": loops.get("state")}
        if loops.get("message"):
            minimal["loops"]["message"] = clip_bytes(loops["message"], 120)
    if isinstance(payload.get("deferred"), list):
        minimal["deferred"] = [
            {"section": clip_bytes(item.get("section"), 30),
             "reason": clip_bytes(item.get("reason"), 30)}
            for item in payload["deferred"][:4] if isinstance(item, dict)
        ]
    notes = payload.get("notes") or []
    minimal["notes"] = [clip_bytes(note, 120) for note in notes[-3:]] or [
        "minimal payload fallback applied to fit JSON budget"]

    for key in ("resolve", "deferred", "loops", "notes", "index",
                "governance"):
        if payload_bytes(minimal) <= limit:
            break
        minimal.pop(key, None)
    if payload_bytes(minimal) > limit:
        section_min = minimal.get("active_index")
        if isinstance(section_min, dict):
            if section_min.get("items"):
                section_min["items"] = []
                section_min["shown"] = 0
                section_min["omitted"] = section_min.get("total", 0)
                section_min["truncated"] = True
                section_min.setdefault("read_entry", READ_ENTRY)
                section_min.setdefault("progress_entry", PROGRESS_ENTRY)
            for key in ("definition", "pointer_template"):
                if payload_bytes(minimal) <= limit:
                    break
                section_min.pop(key, None)
        if payload_bytes(minimal) > limit:
            minimal.pop("active_index", None)
    while payload_bytes(minimal) > limit and len(minimal) > 2:
        for key in list(minimal):
            if key not in ("schema", "truncated"):
                minimal.pop(key, None)
                break
    return minimal


# ── text rendering ──────────────────────────────────────────────────────────


def format_index_line(index):
    """One text line: status plus degraded/pending_rebuild markers, no path."""
    if not isinstance(index, dict):
        return "index: unknown"
    line = "index: %s" % (index.get("status") or "unknown")
    flags = [name for name in ("degraded", "pending_rebuild")
             if index.get(name)]
    if flags:
        line += " (%s)" % ", ".join(flags)
    return line


def format_lines(section, limit=MAX_TEXT_ROWS):
    """Summary line + up to ``limit`` row lines + omission disclosure."""
    if not isinstance(section, dict):
        return []
    items = [item for item in (section.get("items") or [])
             if isinstance(item, dict)]
    lines = [
        "active_index: total %s shown %s truncated %s compressed %s | pointer: %s"
        % (section.get("total", len(items)),
           section.get("shown", len(items)),
           str(bool(section.get("truncated"))).lower(),
           str(bool(section.get("compressed"))).lower(),
           section.get("pointer_template") or POINTER_TEMPLATE)
    ]
    if section.get("state") == "governance_missing":
        lines.append("  (governance directory missing; no active units projected)")
        return lines
    shown = items[:max(0, int(limit))]
    for item in shown:
        if item.get("compact"):
            marker = ("session, compact" if item.get("session")
                      else "compact")
            lines.append("  - %s (%s) — %s" % (
                item.get("id"), marker, item.get("title") or ""))
            continue
        blockers = item.get("blockers") or []
        blocker_text = (", ".join(str(value) for value in blockers)
                        if blockers else "none")
        if item.get("blockers_more"):
            blocker_text += " (+%s more)" % item.get("blockers_more")
        lines.append("  - %s [%s/%s %s] blockers: %s" % (
            item.get("id"),
            item.get("status") or "-",
            item.get("phase") or "-",
            item.get("gate") or "-",
            blocker_text))
    omitted = int(section.get("omitted") or 0)
    if omitted or len(items) > len(shown):
        remaining = omitted if omitted else len(items) - len(shown)
        if remaining:
            lines.append(
                "  ... %d further active unit(s): loop status --json / "
                "governance-progress --format json" % remaining)
    return lines
