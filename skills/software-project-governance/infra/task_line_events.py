"""FIX-717 — low-level task-level review-line path events.

Pure definitions and read-only classification shared by the goal bridge,
``review_record`` (normal and bridge-unavailable paths) and the writers.
This module never imports ``goal_bridge``: the path-record field validation,
its menu and regexes, the machine marker parser/renderer and the task-level
event grouping all live here (design addendum 5 E1).  Only the archive row
source (``governance_archive_data``), the evidence row types and the shared
read-only snapshot helper (``governance_readers.read_health_snapshot``) are
needed.
"""

from __future__ import annotations

import re
from pathlib import Path

#: FIX-690 §3.8: the task-level (no goal artifact) line's EVD row types.
TASK_LINE_PATH_TYPE = "换路径"
TASK_LINE_PARKED_TYPE = "换路径-停放"
PATH_SWITCH_EVD_TYPE = TASK_LINE_PATH_TYPE
PATH_SWITCH_PARKED_EVD_TYPE = TASK_LINE_PARKED_TYPE

PATH_SWITCH_MARKER_PREFIX = "path-switch evidence: "
_REVIEW_ROUND_RE = re.compile(r"^REVIEW-[A-Za-z0-9._-]+-R(\d+)(?:-[A-Za-z0-9-]+)?$")
_REVIEW_ROUND_PARTS_RE = re.compile(
    r"^REVIEW-(?P<task>[A-Za-z0-9._-]+)-R(?P<round>\d+)(?:-[A-Za-z0-9-]+)?$")
_PATH_TRIGGER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_GOAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PATH_SWITCH_MARKER_RE = re.compile(
    re.escape(PATH_SWITCH_MARKER_PREFIX)
    + r"trigger_id=(?P<trigger_id>[A-Za-z0-9._:-]+); "
      r"trigger_review=(?P<trigger_review>REVIEW-[A-Za-z0-9._-]+-R\d+"
      r"(?:-[A-Za-z0-9-]+)?); "
      r"switch_type=(?P<switch_type>[A-Za-z0-9._-]+); "
      r"line=(?P<line>record_only|goal=[A-Za-z0-9._-]+); "
      r"unresolved_findings=(?P<unresolved_findings>.+?)(?:\s*（机器写入：|$)")

#: 换思路菜单（闭集、配置面数据）.
SWITCH_MENU = (
    {"id": "narrow-step", "description": "拆小或收窄当前步骤"},
    {"id": "probe-prototype", "description": "先做探针原型减少未知"},
    {"id": "research-precedent", "description": "调研业界做法与先例"},
    {"id": "swap-actor-or-tool", "description": "换工具、换角色或换执行者"},
    {"id": "replan-from-goal", "description": "回到用户目标重新规划"},
)
_SWITCH_IDS = tuple(item["id"] for item in SWITCH_MENU)


def _normalized_idea(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _validate_unresolved_findings(unresolved_findings, idea):
    text = str(unresolved_findings or "").strip()
    if not text:
        return None, "unresolved_findings must be nonempty text (FIX-690 §2.1)"
    if _normalized_idea(text) == _normalized_idea(idea):
        return None, ("unresolved_findings must name an actual unresolved "
                      "finding, not repeat the idea")
    return text, None


def validate_path_record_fields(*, trigger_id, switch_type, line,
                                unresolved_findings, trigger_review="",
                                idea=""):
    """FIX-690 §3.2/§3.8 — ONE field-shape validation for every channel."""
    trigger_id = str(trigger_id or "").strip()
    trigger_review = str(trigger_review or "").strip()
    switch_type = str(switch_type or "").strip()
    line = str(line or "").strip()
    if not trigger_id or not _PATH_TRIGGER_ID_RE.fullmatch(trigger_id):
        return None, ("path trigger_id must be nonempty "
                      "[A-Za-z0-9][A-Za-z0-9._:-]* (got {0!r})".format(
                          trigger_id))
    if trigger_review and not _REVIEW_ROUND_RE.fullmatch(trigger_review):
        return None, ("trigger_review must be REVIEW-<task>-R<n> "
                      "(got {0!r})".format(trigger_review))
    if switch_type not in _SWITCH_IDS:
        return None, "switch_type must be one of {0}".format(list(_SWITCH_IDS))
    if line == "record_only":
        pass
    elif line.startswith("goal=") and _GOAL_ID_RE.fullmatch(line[len("goal="):]):
        pass
    else:
        return None, ("line must be record_only or goal=<goal_id> "
                      "(got {0!r})".format(line))
    unresolved, problem = _validate_unresolved_findings(
        unresolved_findings, idea)
    if problem:
        return None, problem
    return {"trigger_id": trigger_id, "trigger_review": trigger_review,
            "switch_type": switch_type, "line": line,
            "unresolved_findings": unresolved}, None


def render_path_switch_marker(fields) -> str:
    """The machine marker segment for one path record (design §3.8)."""
    return (PATH_SWITCH_MARKER_PREFIX
            + "trigger_id={trigger_id}; trigger_review={trigger_review}; "
              "switch_type={switch_type}; line={line}; "
              "unresolved_findings={unresolved_findings}").format(**fields)


def parse_path_switch_marker(text):
    """Parse the machine marker segment out of a record text, or ``None``."""
    match = _PATH_SWITCH_MARKER_RE.search(str(text or ""))
    return match.groupdict() if match else None


def review_round_parts(value):
    """Return ``(task, round)`` for a REVIEW-<task>-R<n> id, or ``None``."""
    match = _REVIEW_ROUND_PARTS_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    return match.group("task"), int(match.group("round"))


def _task_line_row_index(governance_dir):
    """Read the EVD family once and group task-line rows by task id."""
    from governance_archive_data import GovernanceDataSource

    try:
        rows = GovernanceDataSource(Path(governance_dir)).get_all_family_rows(
            "EVD")
    except (OSError, ValueError, UnicodeError) as exc:
        return None, "evidence ledger unreadable: {0}".format(exc)
    ordered = ([item for item in rows if item.get("source") == "cold"]
               + [item for item in rows if item.get("source") != "cold"])
    grouped = {}
    for item in ordered:
        line = item.get("line") or ""
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        if cells[2] not in (TASK_LINE_PATH_TYPE, TASK_LINE_PARKED_TYPE):
            continue
        grouped.setdefault(cells[1], []).append({
            "evd_id": cells[0],
            "type": cells[2],
            "date": cells[7] if len(cells) > 7 else "",
            "text": line.strip(),
            "cells": cells,
            "marker": parse_path_switch_marker(line),
        })
    return grouped, None


def task_line_rows(governance_dir, task_id):
    """FIX-690 §3.8 — the task-level line's EVD rows, archives included.

    Returns ``(rows, error)`` in append order: archive volumes first, then
    the hot working set.  Each row is ``{"evd_id", "type", "date", "text",
    "cells", "marker"}``; ``marker`` is the parsed machine segment or None.
    The grouped row index is shared inside one read-only snapshot pass
    (``read_health_snapshot``) and read fresh outside it.
    """
    from governance_readers import read_health_snapshot

    grouped, error = read_health_snapshot(
        _task_line_row_index, Path(governance_dir))
    if error:
        return [], error
    return list(grouped.get(str(task_id or ""), [])), None


def _marker_fields_valid(marker):
    """True when the parsed marker passes the one field validation."""
    if not marker:
        return False
    _fields, problem = validate_path_record_fields(
        trigger_id=marker.get("trigger_id"),
        trigger_review=marker.get("trigger_review"),
        switch_type=marker.get("switch_type"),
        line=marker.get("line"),
        unresolved_findings=marker.get("unresolved_findings"))
    return problem is None


def classify_row(row):
    """One task-line row's event kind (C1/C4/E1).

    ``parking`` for ``换路径-停放`` control events; ``task_event`` when the
    machine marker parses AND ``line=record_only`` AND the field validation
    passes; ``goal_record`` for a parseable ``line=goal=<id>`` record;
    ``other`` for every other row (no marker or invalid fields).
    """
    if row.get("type") == TASK_LINE_PARKED_TYPE:
        return "parking"
    marker = row.get("marker")
    if marker and str(marker.get("line") or "").startswith("goal="):
        return "goal_record"
    if marker and str(marker.get("line") or "") == "record_only" \
            and _marker_fields_valid(marker):
        return "task_event"
    return "other"


def task_line_events(governance_dir, task_id):
    """Group the task line's rows by machine marker, preserving append order.

    Returns ``{"ok": True, "rows", "events", "task_events", "goal_records",
    "other_rows", "parking_rows", "parked_row"}`` or ``{"ok": False,
    "reason"}`` when the evidence ledger cannot be read.  The classification
    always runs the same field validation, whether or not the goal bridge
    module is importable (addendum 5 E1).
    """
    rows, error = task_line_rows(governance_dir, task_id)
    if error:
        return {"ok": False, "reason": error}
    events = []
    task_events = []
    goal_records = []
    other_rows = []
    parking_rows = []
    parked_row = None
    reverse_until = None
    for index, row in enumerate(rows):
        kind = classify_row(row)
        events.append({"kind": kind, "row": row})
        if kind == "parking":
            parking_rows.append(row)
            parked_row = row["evd_id"]
            reverse_until = _same_write_main_after(rows, index, row)
        elif kind == "task_event":
            task_events.append(row)
            if parked_row is None:
                pass
            elif reverse_until is not None and index <= reverse_until:
                # Reverse archive distribution (parking archived, its earlier
                # same-write main row and older rows still hot): the read
                # order cold-then-hot puts those older rows after the parking
                # row.  They must not clear the parking fact; the handoff then
                # reports the missing adjacent main row as an integrity
                # diagnostic (addendum 4 D5 / addendum 5 E4).  A row after the
                # displaced main row is newer and clears normally.
                pass
            else:
                parked_row = None
                reverse_until = None
        elif kind == "goal_record":
            goal_records.append(row)
        else:
            other_rows.append(row)
    return {"ok": True, "rows": rows, "events": events,
            "task_events": task_events, "goal_records": goal_records,
            "other_rows": other_rows, "parking_rows": parking_rows,
            "parked_row": parked_row}


def task_line_parked_row(governance_dir, task_id):
    """The task-level line's parked row id, or ``None`` (archives covered).

    Raises ``ValueError`` when the evidence ledger cannot be read — the
    guard converts that to its fail-closed unreadable refusal.
    """
    events = task_line_events(governance_dir, task_id)
    if not events.get("ok"):
        raise ValueError(events.get("reason"))
    return events.get("parked_row")


def _evd_number(row_id):
    match = re.fullmatch(r"EVD-(\d+)", str(row_id or "").strip())
    return int(match.group(1)) if match else None


def _writer_op_id(row):
    cells = row.get("cells") or []
    if len(cells) < 5:
        return None
    try:
        from checks.evidence_domain import parse_evidence_writer_marker
        match = parse_evidence_writer_marker(cells[4])
    except Exception:  # noqa: BLE001 — an unavailable parser is no proof
        return None
    return match.group("op_id") if match else None


def parking_handoff_at(rows, park_index):
    """The same-write handoff facts for the parking row at ``park_index``."""
    parked = rows[park_index]
    parked_id = parked["evd_id"]
    main = rows[park_index - 1] if park_index > 0 else None
    base = {"parked_row": parked_id,
            "main_row": main["evd_id"] if main is not None else None,
            "trigger_review": None, "trigger_id": None}

    def broken(diagnostic):
        return {**base, "ok": False, "diagnostic": diagnostic}

    if main is None:
        return broken(
            "停放行 {0} 之前找不到同一笔写入的主行".format(parked_id))
    if main["type"] != TASK_LINE_PATH_TYPE:
        return broken(
            "停放行 {0} 之前紧邻的行 {1} 不是换路径主行".format(
                parked_id, main["evd_id"]))
    marker = main.get("marker") or {}
    if not marker or str(marker.get("line") or "") != "record_only" \
            or not _marker_fields_valid(marker):
        return broken(
            "主行 {0} 没有可解析且字段合法的任务级路径机器标记".format(
                main["evd_id"]))
    main_num, park_num = _evd_number(main["evd_id"]), _evd_number(parked_id)
    if main_num is None or park_num is None or park_num != main_num + 1:
        return broken(
            "停放行 {0} 不是主行 {1} 之后的下一个编号".format(
                parked_id, main["evd_id"]))
    main_op, park_op = _writer_op_id(main), _writer_op_id(parked)
    if main_op is None or park_op is None:
        return broken(
            "主行 {0} 或停放行 {1} 的机器写入标记解析不出".format(
                main["evd_id"], parked_id))
    if main_op != park_op:
        return broken(
            "主行 {0} 与停放行 {1} 的机器写入操作标识不同".format(
                main["evd_id"], parked_id))
    return {**base, "ok": True,
            "trigger_review": marker.get("trigger_review"),
            "trigger_id": marker.get("trigger_id")}


def _same_write_main_after(rows, park_index, parked_row):
    """Index of the parking row's same-write main row when read AFTER it.

    In the reverse archive distribution (parking cold, main hot) the formal
    writer's shared ``op_id`` and adjacent EVD number identify the displaced
    main row.  Returns ``None`` for normal distributions or manual rows.
    """
    park_op = _writer_op_id(parked_row)
    park_num = _evd_number(parked_row.get("evd_id"))
    if park_op is None or park_num is None:
        return None
    for index in range(park_index + 1, len(rows)):
        candidate = rows[index]
        if candidate.get("type") != TASK_LINE_PATH_TYPE:
            continue
        if _evd_number(candidate.get("evd_id")) != park_num - 1:
            continue
        if _writer_op_id(candidate) == park_op:
            return index
    return None


def task_line_parking_handoff(governance_dir, task_id, *, events=None):
    """FIX-717 B1/C3 — the parked row's same-write main row and trigger round.

    Returns ``None`` when the task line is not parked.  When parked, returns
    ``{"ok": True, "parked_row", "main_row", "trigger_review",
    "trigger_id"}`` only when the parking row immediately follows its main
    path row in the task-filtered append order, the parking row id is the
    next number after the main row, and both rows' writer markers parse with
    the same ``op_id``.  Any other shape returns ``{"ok": False, ...,
    "trigger_review": None, "diagnostic": ...}`` — no fabricated trigger.
    """
    if events is None:
        events = task_line_events(governance_dir, task_id)
    if not events.get("ok"):
        raise ValueError(events.get("reason"))
    parked_id = events.get("parked_row")
    if not parked_id:
        return None
    rows = events["rows"]
    park_index = next(index for index, row in enumerate(rows)
                      if row["evd_id"] == parked_id)
    return parking_handoff_at(rows, park_index)
