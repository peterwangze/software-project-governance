"""Read-only progress surface — FEAT-147 (0.104.0 D4).

One screen answers goal / completed / in_progress / pending / next from
read-only governance projections, with a documented budget and zero writes.

Design anchors (docs/architecture/governance-records-evolution-design.md):

* §7.4: ``governance-progress`` presents goal, completed, in-progress,
  pending and next in one screen, zero writes.  Active units are
  ``flow-unit-runtime.json`` units whose gate status is not terminal, plus
  plan-tracker.md tasks in 未开始/进行中/待审查/开发中/triaged, plus the
  session-bound units.  Over budget, pending-verdict rows compress to
  id+title first, then rows truncate from the tail with ``truncated``,
  ``total`` and ``omitted`` disclosures (session unit preserved).
* §4.3/§7.4/E10: read-only, zero ``.governance`` writes, zero git writes,
  zero subprocesses, never returns a hot ledger's full text.
* §4.5: a missing ``.governance/`` returns a structured governance-missing
  status with a remedy (run in the maintained workspace or read a read-only
  export package) — never an empty silent set.
* D4 acceptance: elapsed under the 3s budget (fail-safe partial result plus
  ``deferred`` on exhaustion), JSON ≤ 8KB, text ≤ 40 lines; no index still
  works and reports the D1 index status (read-only ``status_index``; never
  triggers rebuild/refresh).

Boundary (same discipline as bootstrap_aggregate.py): this module does not
import ``verify_workflow``.  Stdlib-only at import time; engine-free peer
helpers are imported function-locally.

Usage:
    python <plugin_home>/infra/verify_workflow.py governance-progress \\
        [--unit <id>] [--format json|text] [--budget-ms N]
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import task_priority

REPORT_SCHEMA = "governance-progress/1"
DEFAULT_BUDGET_MS = 3000
#: Raw stdout JSON cap incl. print()'s trailing newline. Windows text mode
#: translates "\n" to "\r\n" (2 bytes); reserve 2 bytes so raw stdout bytes
#: (payload + CRLF or LF) stay <= MAX_JSON_BYTES.
MAX_JSON_BYTES = 8192
PAYLOAD_BYTES_LIMIT = MAX_JSON_BYTES - 2
MAX_TEXT_LINES = 40

GOVERNANCE_MISSING_MESSAGE = "治理目录缺失：当前项目根下没有 .governance/ 目录。"
GOVERNANCE_MISSING_REMEDY = (
    "在维护工作区运行（含 .governance/ 的项目根），或读取只读导出包；"
    "本命令不创建治理目录。")
HOST_ROOT_UNAVAILABLE_MESSAGE = "HOST_PROJECT_ROOT 无法解析：未获得可用项目根。"
HOST_ROOT_UNAVAILABLE_REMEDY = (
    "用 --project-root <目录> 指定包含 .governance/ 的项目根后重试。")
UNIT_NOT_FOUND_REMEDY = (
    "用 --unit <id> 从活跃单元列表选择，或运行 loop status --json 查看全部单元。")
SESSION_DETAIL_POINTER = "loop status --unit <id> --json"

_TERMINAL_GATE_STATUSES = frozenset({"passed", "completed", "closed", "done", "withdrawn"})
_OP_ANCHOR_RE = re.compile(r"〔op-[0-9a-f]+〕")
_TASK_ID_RE = re.compile(r"^(?:FEAT|FIX|REL|DOC|AUDIT|MAINT)-[0-9]+$")
_TABLE_SEP_RE = re.compile(r"^\|[\s:\-|]+\|$")
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s\"'<>|]+")
_PRIORITY_RE = re.compile(r"\bP([0-3])\b")

#: Ordered build phases; exhaustion at one phase defers it and every later one.
PHASES = (
    "index", "plan", "runtime", "pending_questions",
    "goal", "completed", "in_progress", "pending", "next",
)

_EMERGENCY_CLIP = 80


class _BudgetExhausted(Exception):
    """Internal control flow: the wall-clock deadline has passed."""

    def __init__(self, section):
        super().__init__(section)
        self.section = section


def _utc_now():
    return datetime.now(timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def _clip(value, limit=120):
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _sanitize_index_text(value, governance_root=None):
    """Strip absolute roots/paths from index-side diagnostics."""
    text = str(value or "")
    if governance_root is not None:
        try:
            root = Path(governance_root).resolve()
            text = text.replace(str(root), ".governance")
            text = text.replace(str(root.parent), "<PROJECT_ROOT>")
        except (OSError, RuntimeError, ValueError):
            pass
    text = _ABS_PATH_RE.sub("<path>", text)
    return _clip(text, 160)


def map_index_status(raw, governance_root=None):
    """Map a D1 ``status_index`` payload to stable, path-free progress fields.

    ``mode=read_only_status`` records status only: D4's goal/completed/
    in_progress/pending/next data always comes from source projections
    (``data_source="source_projection"``, ``index_used_for_data=False``),
    never from index queries, whether the index is fresh or not.
    """
    raw = raw if isinstance(raw, dict) else {}
    status = raw.get("status")
    status = str(status) if status else "unknown"
    out = {
        "status": status,
        "index_exists": bool(raw.get("index_exists")),
        "pending_rebuild": bool(raw.get("pending_rebuild")),
        "degraded": status != "fresh",
        "mode": "read_only_status",
        "data_source": "source_projection",
        "index_used_for_data": False,
    }
    freshness = raw.get("freshness")
    if isinstance(freshness, dict):
        out["freshness"] = {
            key: freshness.get(key)
            for key in ("added_count", "changed_count", "removed_count")
            if key in freshness
        }
    capabilities = raw.get("capabilities")
    if isinstance(capabilities, dict):
        out["capabilities"] = {
            key: capabilities.get(key)
            for key in ("fts5", "wal_whitelisted", "sqlite_version")
            if key in capabilities
        }
    if status == "pending_rebuild" and isinstance(raw.get("pending_marker"), dict):
        out["reason"] = _clip(
            _sanitize_index_text(raw["pending_marker"].get("reason"), governance_root),
            80)
    elif raw.get("error_detail"):
        out["detail"] = _sanitize_index_text(raw["error_detail"], governance_root)
    elif isinstance(raw.get("reason"), str) and raw.get("reason"):
        out["detail"] = _sanitize_index_text(raw["reason"], governance_root)
    return out


def _index_section(gov_dir, remaining_ms):
    """Read-only index status (D1 ``status_index``) — never rebuild/refresh."""
    try:
        import governance_index
        raw = governance_index.status_index(
            str(gov_dir), budget_ms=max(0, int(remaining_ms)))
    except Exception as exc:  # status disclosure only; progress still works
        return {
            "status": "unavailable",
            "index_exists": False,
            "pending_rebuild": False,
            "degraded": True,
            "mode": "read_only_status",
            "data_source": "source_projection",
            "index_used_for_data": False,
            "detail": _sanitize_index_text(str(exc), gov_dir),
        }
    return map_index_status(raw, gov_dir)


# ── plan-tracker projection (streamed; never embeds hot-ledger text) ────────


def _plan_cells(line):
    from governance_readers import plan_table_cells
    return plan_table_cells(line)


def _clean_cell(value):
    return str(value or "").strip().strip("`").replace("**", "").strip()


def _plan_header_index(header):
    idx = {}
    for pos, raw in enumerate(header):
        key = _clean_cell(raw)
        if key == "ID":
            idx.setdefault("id", pos)
        elif key == "状态":
            idx.setdefault("status", pos)
        elif key == "优先级":
            idx.setdefault("priority", pos)
        elif key in ("事项", "任务项", "任务名称"):
            idx.setdefault("title", pos)
        elif key == "目标版本":
            idx.setdefault("target_version", pos)
    if "id" in idx and "status" in idx:
        return idx
    return None


def _task_id_in_cells(cells):
    for cell in cells[:4]:
        candidate = _clean_cell(cell)
        if _TASK_ID_RE.fullmatch(candidate):
            return candidate
    return None


def _task_row_from_cells(cells, header_index, order):
    if header_index is not None and len(cells) > max(header_index.values()):
        def cell(key):
            pos = header_index.get(key)
            return _clean_cell(cells[pos]) if pos is not None else ""
        task_id = cell("id")
        if not _TASK_ID_RE.fullmatch(task_id):
            return None
        return {
            "id": task_id, "priority": cell("priority"),
            "title": cell("title"), "status": cell("status"),
            "target_version": cell("target_version"),
            "width": len(cells), "order": order,
        }
    if len(cells) != 7:
        return None
    task_id = _task_id_in_cells(cells)
    if not task_id:
        return None
    pos = next(i for i, cell in enumerate(cells[:4]) if _clean_cell(cell) == task_id)
    return {
        "id": task_id,
        "priority": _clean_cell(cells[pos - 1]) if pos >= 1 else "",
        "title": _clean_cell(cells[pos + 1]) if pos + 1 < len(cells) else "",
        "status": _clean_cell(cells[-1]),
        "target_version": _clean_cell(cells[pos + 3]) if pos + 3 < len(cells) else "",
        "width": len(cells), "order": order,
    }


def scan_plan_tracker(path, check=None):
    """Stream plan-tracker.md into project config and task-row projections.

    ``check`` (optional) is called periodically with section name ``plan`` so
    a deadline passed to the builder can defer an in-progress stream.
    """
    info = {
        "project_name": "", "project_title": "", "project_goal": "",
        "workflow_version": "", "tasks": [], "by_id": {},
    }
    try:
        stream = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return info
    order = 0
    line_no = 0
    in_config = False
    prev_header = None
    table_header = None
    table_index = None
    try:
        with stream:
            for raw in stream:
                line_no += 1
                if check is not None and line_no % 256 == 0:
                    check("plan")
                stripped = raw.rstrip("\r\n").strip()
                if stripped.startswith("# ") and not stripped.startswith("## "):
                    if not info["project_title"]:
                        info["project_title"] = _clip(stripped[2:], 60)
                if stripped.startswith("## "):
                    in_config = stripped == "## 项目配置" or stripped.startswith("## 项目配置")
                    prev_header = None
                    table_header = None
                    table_index = None
                    continue
                if in_config:
                    match = re.match(r"- \*\*(.+?)\*\*:\s*(.+)", stripped)
                    if match:
                        key, value = match.group(1).strip(), match.group(2).strip()
                        if key == "项目名称":
                            info["project_name"] = _clip(value, 80)
                        elif key == "项目目标":
                            info["project_goal"] = _clip(value, 220)
                        elif key == "工作流版本":
                            info["workflow_version"] = _clip(value, 40)
                    continue
                if not stripped.startswith("|"):
                    if not stripped:
                        continue
                    prev_header = None
                    table_header = None
                    table_index = None
                    continue
                cells = _plan_cells(stripped)
                if not cells:
                    continue
                if table_header is None:
                    if prev_header is None:
                        prev_header = cells
                    elif _TABLE_SEP_RE.match(stripped):
                        table_header = prev_header
                        table_index = _plan_header_index(table_header)
                        prev_header = None
                    else:
                        prev_header = cells
                    continue
                if _TABLE_SEP_RE.match(stripped):
                    continue
                row = _task_row_from_cells(cells, table_index, order)
                if row is None:
                    continue
                previous = info["by_id"].get(row["id"])
                if previous is None:
                    order += 1
                    row["order"] = order
                    info["by_id"][row["id"]] = row
                elif row["width"] > previous["width"]:
                    row["order"] = previous["order"]
                    info["by_id"][row["id"]] = row
    except (OSError, UnicodeError, ValueError):
        pass
    if not info["project_name"] and info["project_title"]:
        info["project_name"] = info["project_title"]
    info["tasks"] = sorted(info["by_id"].values(), key=lambda row: row["order"])
    return info


def _status_without_anchor(status):
    return _OP_ANCHOR_RE.sub("", str(status or "")).strip()


def _is_plan_active(status):
    text = _status_without_anchor(status)
    return (text.startswith("triaged") or "未开始" in text
            or "进行中" in text or "待审查" in text or "开发中" in text)


def _is_plan_blocked(status):
    text = _status_without_anchor(status)
    return any(token in text for token in ("⛔", "BLOCKED", "阻塞", "停放"))


def _is_plan_completed(status):
    # REL-108 S25 single task-row completion predicate (anchored committed,
    # ✅ completed reading, legacy exact 已完成).  No second handwritten check.
    return task_priority.task_row_is_completed(status)


def _priority_rank(priority):
    match = _PRIORITY_RE.search(str(priority or ""))
    return int(match.group(1)) if match else 9


# ── flow-unit-runtime projection ────────────────────────────────────────────


def _load_runtime(gov_dir):
    path = gov_dir / "flow-unit-runtime.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], "absent"
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "invalid"
    if not isinstance(data, dict) or not isinstance(data.get("flow_units"), list):
        return [], "invalid"
    return [unit for unit in data["flow_units"] if isinstance(unit, dict)], None


def _build_unit_records(raw_units):
    records = []
    by_id = {}
    children = {}
    for index, raw in enumerate(raw_units):
        uid = raw.get("flow_unit_id")
        if not isinstance(uid, str) or not uid:
            continue
        gate = raw.get("gate_state") if isinstance(raw.get("gate_state"), dict) else {}
        loop = raw.get("loop_state") if isinstance(raw.get("loop_state"), dict) else {}
        fuse = loop.get("fuse") if isinstance(loop.get("fuse"), dict) else {}
        returns = loop.get("return_to") if isinstance(loop.get("return_to"), list) else []
        raw_blockers = raw.get("blockers") if isinstance(raw.get("blockers"), list) else []
        blockers = [_clip(item, 60) for item in raw_blockers[:3]]
        dependencies = [
            item for item in (raw.get("dependencies") or [])
            if isinstance(item, str)
        ] if isinstance(raw.get("dependencies"), list) else []
        record = {
            "id": uid,
            "task_id": raw.get("task_id") if isinstance(raw.get("task_id"), str) else uid,
            "order": index,
            "title": _clip(raw.get("title") or raw.get("goal") or "", 45),
            "goal": _clip(raw.get("goal") or raw.get("title") or "", 200),
            "acceptance": _clip(raw.get("acceptance") or "", 220),
            "runtime_status": str(raw.get("runtime_status") or "unknown"),
            "gate_id": gate.get("gate_id"),
            "gate_status": gate.get("status"),
            "tier": loop.get("active_loop_tier"),
            "phase": loop.get("agent_phase"),
            "active_loop": bool(loop.get("active_loop")),
            "fuse_tripped": bool(fuse.get("tripped")),
            "return_to": returns[-1] if returns else None,
            "blockers": blockers,
            "dependencies": dependencies,
            "gate_history": raw.get("gate_history") if isinstance(raw.get("gate_history"), list) else [],
            "root_contract": raw.get("root_contract") if isinstance(raw.get("root_contract"), dict) else None,
            "_raw": raw,
        }
        records.append(record)
        by_id[uid] = record
    for raw in raw_units:
        uid = raw.get("flow_unit_id")
        parent = raw.get("parent_unit_id")
        if isinstance(uid, str) and isinstance(parent, str):
            children.setdefault(parent, []).append(uid)
    return records, by_id, children


def _synthetic_record(row, order):
    status = _status_without_anchor(row.get("status"))
    return {
        "id": row["id"], "task_id": row["id"], "order": order,
        "title": _clip(row.get("title") or row["id"], 45),
        "goal": _clip(row.get("title") or row["id"], 200),
        "acceptance": "", "runtime_status": _clip(status or "planned", 40),
        "gate_id": None, "gate_status": None, "tier": None, "phase": None,
        "active_loop": False, "fuse_tripped": False, "return_to": None,
        "blockers": [], "dependencies": [], "gate_history": [],
        "root_contract": None, "_raw": None,
    }


def _dependency_waiting(record, by_id):
    waiting = []
    for dep in record.get("dependencies") or []:
        target = by_id.get(dep)
        if target is None or target.get("runtime_status") != "completed":
            waiting.append(dep)
    return waiting[:4]


def _open_children(record, by_id, children):
    return [
        child for child in children.get(record["id"], [])
        if child in by_id and by_id[child].get("runtime_status") != "completed"
    ][:4]


def _signals(record, plan_row, waiting):
    plan_status = _status_without_anchor(plan_row.get("status") if plan_row else "")
    history = record.get("gate_history") or []
    last = history[-1] if history and isinstance(history[-1], dict) else {}
    last_result = last.get("result") if isinstance(last.get("result"), str) else None
    gate_status = record.get("gate_status")
    blocked = bool(record.get("blockers")) or record.get("runtime_status") == "blocked" \
        or gate_status == "blocked" or bool(waiting)
    needs_verdict = bool(
        record.get("blockers") or record.get("return_to")
        or record.get("fuse_tripped")
        or gate_status in ("failed", "blocked", "escalated", "unverified")
        or _is_plan_blocked(plan_status))
    pending_review = (
        "待审查" in plan_status
        or (last_result == "NEEDS_CHANGE"
            and record.get("runtime_status") != "completed"))
    return {
        "blocked": blocked, "needs_verdict": needs_verdict,
        "pending_review": pending_review,
        "plan_status": plan_status, "last_result": last_result,
    }


def _derive_next_action(record, waiting, open_children):
    raw = record.get("_raw")
    if raw is not None:
        try:
            from governance_readers import _active_unit_action, _pending_unit_action
        except Exception:
            _active_unit_action = _pending_unit_action = None
        if _pending_unit_action is not None:
            try:
                action = _pending_unit_action(raw, waiting, open_children, suppressed=False)
            except Exception:
                action = None
            if action:
                return action
            try:
                action = _active_unit_action(
                    raw, record.get("return_to"), root=None, suppressed=False)
            except Exception:
                action = None
            if action:
                return action
    if record.get("runtime_status") == "completed":
        return "Work unit complete."
    if record.get("runtime_status") == "withdrawn":
        return "Withdrawn."
    if record.get("runtime_status") == "blocked":
        return "Resolve the blocker and record the evidence."
    return "Check the unit state with loop status --unit %s --json." % record["id"]


def _session_tasks(root):
    try:
        from governance_readers import registered_lock_tasks
        tasks = registered_lock_tasks(root)
    except Exception:
        return set()
    return set(tasks) if tasks is not None else set()


def _collect_active(records, by_id, plan_info, session_tasks, children):
    flow_active = {
        record["id"] for record in records
        if str(record.get("gate_status") or "") not in _TERMINAL_GATE_STATUSES
    }
    plan_active_ids = {
        row["id"] for row in plan_info["tasks"] if _is_plan_active(row["status"])
    }
    session_ids = set(session_tasks)
    candidates = []
    for record in records:
        if (record["id"] in flow_active
                or record["task_id"] in plan_active_ids
                or record["id"] in session_ids
                or record["task_id"] in session_ids):
            candidates.append(record)
    covered_tasks = {record["task_id"] for record in records} | {record["id"] for record in records}
    for row in plan_info["tasks"]:
        if row["id"] in covered_tasks:
            continue
        if row["id"] in plan_active_ids or row["id"] in session_ids:
            candidates.append(_synthetic_record(row, len(records) + row["order"]))
            covered_tasks.add(row["id"])
    for task_id in sorted(session_ids):
        if task_id in covered_tasks:
            continue
        row = plan_info["by_id"].get(task_id)
        if row is not None:
            candidates.append(_synthetic_record(row, len(records) + 1000))
            covered_tasks.add(task_id)
        elif _TASK_ID_RE.fullmatch(task_id):
            candidates.append(_synthetic_record(
                {"id": task_id, "title": "", "status": "session-bound"}, len(records) + 1000))
            covered_tasks.add(task_id)

    entries = []
    for record in candidates:
        plan_row = plan_info["by_id"].get(record["task_id"]) \
            or plan_info["by_id"].get(record["id"])
        waiting = _dependency_waiting(record, by_id) if record.get("_raw") is not None else []
        open_children = _open_children(record, by_id, children) if record.get("_raw") is not None else []
        flags = _signals(record, plan_row, waiting)
        session = (record["id"] in session_ids or record["task_id"] in session_ids)
        entries.append({
            "record": record, "plan_row": plan_row, "waiting": waiting,
            "open_children": open_children, "flags": flags,
            "session": session,
            "priority_rank": _priority_rank(plan_row.get("priority") if plan_row else ""),
        })
    entries.sort(key=lambda entry: (
        0 if entry["session"] else 1,
        0 if entry["flags"]["needs_verdict"] else 1,
        entry["priority_rank"], entry["record"]["order"],
    ))
    return entries


def _resolve_unit(unit_arg, records, active_entries, plan_info):
    if unit_arg:
        for record in records:
            if record["id"] == unit_arg:
                return record
        matches = [record for record in records if record["task_id"] == unit_arg]
        if matches:
            active_ids = {entry["record"]["id"] for entry in active_entries}
            active_matches = [record for record in matches if record["id"] in active_ids]
            return (active_matches or matches)[0]
        row = plan_info["by_id"].get(unit_arg)
        if row is not None:
            return _synthetic_record(row, 10 ** 6)
        return None
    if active_entries:
        session_entries = [entry for entry in active_entries if entry["session"]]
        return (session_entries or active_entries)[0]["record"]
    return None


# ── section builders ────────────────────────────────────────────────────────


def _question_summary(root):
    try:
        from checks.question_checks import pending_questions_summary
        raw = pending_questions_summary(root)
    except Exception as exc:  # disclosure only, never a progress failure
        return {
            "state": "unavailable", "total": 0, "blocking": 0,
            "blocking_ids": [], "by_state": {},
            "detail": _sanitize_index_text(str(exc), root),
        }
    raw = raw if isinstance(raw, dict) else {}
    by_state = raw.get("by_state") if isinstance(raw.get("by_state"), dict) else {}
    out = {
        "state": str(raw.get("state") or "unknown"),
        "total": int(raw.get("total") or 0),
        "blocking": int(raw.get("blocking") or 0),
        "blocking_ids": [str(item) for item in (raw.get("blocking_ids") or [])][:3],
        "by_state": {str(key): int(value) for key, value in by_state.items()},
    }
    if raw.get("oldest_first_seen"):
        out["oldest_first_seen"] = _clip(raw["oldest_first_seen"], 40)
    return out


def _goal_section(selected, plan_info):
    section = {
        "project": plan_info.get("project_name") or "",
        "project_goal": _clip(plan_info.get("project_goal") or "", 110),
        "unit_id": selected["id"] if selected else None,
        "unit_goal": "",
        "unit_acceptance": "",
        "root_contract": None,
        "source": "flow-unit-runtime.json root_contract + plan-tracker.md 项目目标",
    }
    if selected is None:
        return section
    section["unit_goal"] = _clip(selected.get("goal") or selected.get("title") or "", 120)
    unit_acceptance = _clip(selected.get("acceptance") or "", 140)
    section["unit_acceptance"] = unit_acceptance
    contract = selected.get("root_contract")
    if isinstance(contract, dict):
        projected = {}
        for key, limit in (("unit", 40), ("intent", 80), ("source", 70)):
            if contract.get(key) is not None:
                projected[key] = _clip(contract[key], limit)
        contract_acceptance = _clip(contract.get("acceptance") or "", 120)
        if contract_acceptance:
            projected["acceptance"] = contract_acceptance
            if contract_acceptance == unit_acceptance:
                # Keep one copy: the root contract carries the acceptance.
                section["unit_acceptance"] = ""
        if projected:
            section["root_contract"] = projected
    return section


def _completed_section(records, plan_info):
    tasks = plan_info["tasks"]
    completed_units = [record for record in records if record["runtime_status"] == "completed"]
    recent = []
    history = list(reversed(completed_units))[:3]
    for record in history:
        gate_history = record.get("gate_history") or []
        last = gate_history[-1] if gate_history and isinstance(gate_history[-1], dict) else {}
        recent.append({
            "id": record["id"],
            "title": _clip(record["title"], 40),
            "gate": str(record.get("gate_id") or last.get("gate") or ""),
            "result": _clip(last.get("result") or record.get("gate_status") or "", 24),
        })
    completed_tasks = sum(
        1 for row in tasks
        if _is_plan_completed(row["status"]) and not _is_plan_active(row["status"]))
    return {
        "units_total": len(records),
        "units_completed": len(completed_units),
        "tasks_total": len(tasks),
        "tasks_completed": completed_tasks,
        "recent_units": recent,
    }


def _in_progress_item(entry):
    record = entry["record"]
    flags = entry["flags"]
    item = {
        "id": record["id"],
        "status": record["runtime_status"],
        "phase": record.get("phase"),
        "gate": record.get("gate_id"),
        "gate_status": record.get("gate_status"),
        "blockers": list(record.get("blockers") or [])[:3],
        "title": record["title"],
        "pointer": "loop status --unit %s --json" % record["id"],
    }
    if entry["waiting"]:
        item["waiting_on"] = list(entry["waiting"])[:4]
    labels = []
    if entry["session"]:
        labels.append("session")
    if flags["needs_verdict"]:
        labels.append("needs_verdict")
    if flags["blocked"]:
        labels.append("blocked")
    if flags["pending_review"]:
        labels.append("review")
    if labels:
        item["flags"] = labels
    return item


def _in_progress_section(active_entries):
    items = [_in_progress_item(entry) for entry in active_entries]
    return {
        "total": len(items),
        "truncated": False,
        "omitted": 0,
        "compressed": False,
        "items": items,
        "source": (
            "flow-unit-runtime.json + plan-tracker.md "
            "(loop status --unit <id> --json = verified detail)"),
    }


def _pending_detail(entry):
    record = entry["record"]
    flags = entry["flags"]
    parts = []
    if record.get("blockers"):
        parts.append("blockers: " + ", ".join(record["blockers"]))
    if record.get("return_to"):
        return_to = record["return_to"]
        if isinstance(return_to, dict):
            parts.append("return_to: %s %s" % (
                return_to.get("tier", ""), return_to.get("gate", "")))
        else:
            parts.append("return_to: " + _clip(return_to, 60))
    if record.get("fuse_tripped"):
        parts.append("fuse tripped")
    gate_status = record.get("gate_status")
    if gate_status in ("failed", "blocked", "escalated", "unverified"):
        parts.append("gate %s: %s" % (record.get("gate_id"), gate_status))
    if entry["waiting"]:
        parts.append("waiting_on: " + ", ".join(entry["waiting"]))
    if flags["pending_review"]:
        detail = "待审查"
        if flags["last_result"]:
            detail += ": " + flags["last_result"]
        parts.append(detail)
    if not parts:
        parts.append(_clip(flags["plan_status"] or record["runtime_status"], 60))
    return "; ".join(parts)


def _pending_section(active_entries, plan_info, questions):
    items = []
    seen = set()
    for entry in active_entries:
        record = entry["record"]
        flags = entry["flags"]
        kind = None
        if flags["needs_verdict"] and not flags["blocked"] and not flags["pending_review"]:
            kind = "verdict"
        elif flags["blocked"]:
            kind = "blocked"
        elif flags["pending_review"]:
            kind = "review"
        elif flags["needs_verdict"]:
            kind = "verdict"
        if kind is None:
            continue
        items.append({
            "kind": kind,
            "id": record["id"],
            "title": record["title"],
            "detail": _clip(_pending_detail(entry), 90),
        })
        seen.add(record["id"])
    for row in plan_info["tasks"]:
        if row["id"] in seen or not _is_plan_blocked(row["status"]):
            continue
        items.append({
            "kind": "blocked",
            "id": row["id"],
            "title": _clip(row["title"], 45),
            "detail": "plan status: " + _clip(_status_without_anchor(row["status"]), 40),
        })
        seen.add(row["id"])
    question_total = int(questions.get("total") or 0)
    return {
        "questions": questions,
        "items": items,
        "item_total": len(items),
        "total": len(items) + question_total,
        "truncated": False,
        "omitted": 0,
        "compressed": False,
    }


def _session_snapshot_next(path):
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    capture = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            capture = ("下一步" in stripped or "下次会话优先级" in stripped)
            continue
        if not capture:
            continue
        match = re.match(r"^\s*(?:\d+[.、)]|[-*])\s+(.+)$", line)
        if match:
            return match.group(1).strip()
    return None


def _next_section(selected, active_entries, by_id, children, gov_dir):
    if selected is not None:
        entry = next(
            (item for item in active_entries if item["record"]["id"] == selected["id"]),
            None)
        if entry is not None:
            waiting = entry["waiting"]
            open_children = entry["open_children"]
        else:
            waiting = _dependency_waiting(selected, by_id) if selected.get("_raw") is not None else []
            open_children = _open_children(selected, by_id, children) if selected.get("_raw") is not None else []
        action = _derive_next_action(selected, waiting, open_children)
        return {
            "unit_id": selected["id"],
            "action": _clip(action, 240),
            "source": "flow-unit-runtime.json + governance_readers next-action rules",
            "pointer": "loop status --unit %s --json" % selected["id"],
        }
    snapshot_action = _session_snapshot_next(gov_dir / "session-snapshot.md")
    if snapshot_action:
        return {
            "unit_id": None,
            "action": _clip(snapshot_action, 240),
            "source": "session-snapshot.md",
            "pointer": "loop status --json",
        }
    return {
        "unit_id": None,
        "action": "No active work units recorded; check plan-tracker.md and start a work unit with loop start.",
        "source": "governance-progress fallback",
        "pointer": "loop status --json",
    }


# ── budget + projection clamp ───────────────────────────────────────────────


def _payload_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _disclose(payload, detail):
    notes = payload.get("notes")
    if not isinstance(notes, list):
        notes = []
        payload["notes"] = notes
    if detail not in notes:
        notes.append(detail)


def _clamp_strings(node, limit=_EMERGENCY_CLIP):
    if isinstance(node, str):
        return _clip(node, limit)
    if isinstance(node, list):
        return [_clamp_strings(item, limit) for item in node]
    if isinstance(node, dict):
        return {key: _clamp_strings(value, limit) for key, value in node.items()}
    return node


def _is_session_item(item):
    if not isinstance(item, dict):
        return False
    return bool(item.get("session")) or "session" in (item.get("flags") or [])


def _compact_item(item, *, session=None):
    compact = {
        "id": item.get("id"), "title": item.get("title", ""),
        "compact": True,
    }
    if session is None:
        session = _is_session_item(item)
    if session:
        compact["session"] = True
    return compact


def _compress_pending_rows(payload):
    changed = False
    in_progress = payload.get("in_progress")
    if isinstance(in_progress, dict) and isinstance(in_progress.get("items"), list):
        for item in in_progress["items"]:
            if not isinstance(item, dict):
                continue
            labels = item.get("flags") if isinstance(item.get("flags"), list) else []
            if "needs_verdict" in labels and not item.get("compact"):
                compact = _compact_item(item)
                item.clear()
                item.update(compact)
                changed = True
        if changed:
            in_progress["compressed"] = True
    pending = payload.get("pending")
    if isinstance(pending, dict) and isinstance(pending.get("items"), list):
        pending_changed = False
        for item in pending["items"]:
            if isinstance(item, dict) and item.get("detail") is not None:
                item.pop("detail", None)
                pending_changed = True
        if pending_changed:
            pending["compressed"] = True
            changed = True
    return changed


def _compress_session_rows(payload):
    """Compress session-bound rows to id+title+session when they exceed budget."""
    section = payload.get("in_progress")
    if not isinstance(section, dict) or not isinstance(section.get("items"), list):
        return False
    changed = False
    for item in section["items"]:
        if isinstance(item, dict) and _is_session_item(item) and not item.get("compact"):
            compact = _compact_item(item, session=True)
            item.clear()
            item.update(compact)
            changed = True
    if changed:
        section["compressed"] = True
    return changed


def _truncate_in_progress(payload, over, verdict_session_ids, *, allow_session):
    """Drop rows from the tail while over budget; keep the earliest session row."""
    section = payload.get("in_progress")
    if not isinstance(section, dict) or not isinstance(section.get("items"), list):
        return
    items = section["items"]
    total = int(section.get("total") or len(items))
    omitted = int(section.get("omitted") or 0)
    omitted_verdict = int(section.get("omitted_pending_verdict") or 0)
    omitted_session = int(section.get("omitted_session_count") or 0)
    dropped_any = False
    while items and over():
        non_session = next((
            pos for pos in range(len(items) - 1, -1, -1)
            if not _is_session_item(items[pos])
        ), None)
        if non_session is not None:
            index = non_session
        elif allow_session:
            positions = [pos for pos, item in enumerate(items)
                         if _is_session_item(item)]
            if len(positions) <= 1:
                break
            index = positions[-1]
        else:
            break
        dropped = items.pop(index)
        omitted += 1
        dropped_any = True
        if _is_session_item(dropped):
            omitted_session += 1
        if isinstance(dropped, dict) and (
                "needs_verdict" in (dropped.get("flags") or [])
                or (dropped.get("compact") and not _is_session_item(dropped))
                or dropped.get("id") in verdict_session_ids):
            omitted_verdict += 1
    if dropped_any:
        section["total"] = total
        section["omitted"] = omitted
        section["truncated"] = True
        if omitted_verdict:
            section["omitted_pending_verdict"] = omitted_verdict
        if omitted_session:
            section["omitted_session_count"] = omitted_session
        _disclose(payload, "in_progress rows truncated to budget; earliest session row kept")


def _minimal_projection(payload, limit):
    """Last-resort minimal payload that still fits ``limit`` when possible."""
    minimal = {}
    for key in ("schema", "generated_at", "budget_ms", "status", "duration_ms"):
        if key in payload:
            value = payload[key]
            minimal[key] = _clip(value, 40) if isinstance(value, str) else value
    if "degraded" in payload:
        minimal["degraded"] = bool(payload["degraded"])
    if payload.get("partial"):
        minimal["partial"] = True
    minimal["truncated"] = True

    in_progress = payload.get("in_progress")
    if isinstance(in_progress, dict):
        section = {"truncated": True}
        for key in ("total", "omitted", "omitted_session_count",
                    "omitted_pending_verdict"):
            if in_progress.get(key):
                section[key] = in_progress[key]
        items = in_progress.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            first = items[0]
            compact = {
                "id": _clip(first.get("id"), 40),
                "title": _clip(first.get("title"), 60), "compact": True,
            }
            if _is_session_item(first):
                compact["session"] = True
            section["items"] = [compact]
        minimal["in_progress"] = section

    optional = {}
    index = payload.get("index")
    if isinstance(index, dict):
        optional["index"] = {
            key: index.get(key)
            for key in ("status", "degraded", "data_source")
            if key in index
        }
    goal = payload.get("goal")
    if isinstance(goal, dict):
        projected = {}
        for key in ("unit_id", "unit_goal", "unit_acceptance", "project_goal"):
            if goal.get(key):
                projected[key] = _clip(goal[key], 40)
        contract = goal.get("root_contract")
        if isinstance(contract, dict):
            contract_brief = {}
            for key in ("unit", "intent", "acceptance"):
                if contract.get(key):
                    contract_brief[key] = _clip(contract[key], 50)
            if contract_brief:
                projected["root_contract"] = contract_brief
        if projected:
            optional["goal"] = projected
    completed = payload.get("completed")
    if isinstance(completed, dict):
        optional["completed"] = {
            key: completed.get(key)
            for key in ("units_total", "units_completed", "tasks_total",
                        "tasks_completed")
            if key in completed
        }
    pending = payload.get("pending")
    if isinstance(pending, dict):
        section = {}
        for key in ("total", "truncated", "omitted", "compressed"):
            if key in pending:
                section[key] = pending[key]
        questions = pending.get("questions")
        if isinstance(questions, dict):
            section["questions"] = {
                key: questions.get(key)
                for key in ("state", "total", "blocking")
                if key in questions
            }
        if section:
            optional["pending"] = section
    next_section = payload.get("next")
    if isinstance(next_section, dict):
        optional["next"] = {
            "unit_id": _clip(next_section.get("unit_id"), 40),
            "action": _clip(next_section.get("action"), 60),
        }
    for key in ("available_units", "available_total", "available_omitted"):
        if key in payload:
            value = payload[key]
            optional[key] = [
                _clip(item, 30) for item in value[:5]
            ] if isinstance(value, list) else value
    minimal.update(optional)
    if isinstance(payload.get("deferred"), list):
        minimal["deferred"] = [
            {"section": _clip(item.get("section"), 20),
             "reason": _clip(item.get("reason"), 20)}
            for item in payload["deferred"][:4] if isinstance(item, dict)
        ]
    minimal["notes"] = ["minimal payload fallback applied to fit JSON budget"]

    def fits():
        return _payload_bytes(minimal) <= limit

    if fits():
        return minimal
    for key in ("pending", "completed", "goal", "next", "index", "deferred",
                "notes", "available_units", "available_total",
                "available_omitted"):
        minimal.pop(key, None)
        if fits():
            return minimal
    in_progress_min = minimal.get("in_progress")
    if isinstance(in_progress_min, dict) and in_progress_min.get("items"):
        in_progress_min.pop("items", None)
    if fits():
        return minimal
    for key in ("in_progress", "truncated", "degraded", "partial",
                "generated_at", "duration_ms", "budget_ms"):
        minimal.pop(key, None)
        if fits():
            return minimal
    return minimal


def _enforce_projection_budget(payload, limit=PAYLOAD_BYTES_LIMIT):
    """Hard output-side clamp behind the stdout JSON ≤ 8KB promise.

    Staged and disclosed: compress pending-verdict/pending rows, truncate
    non-session rows from the tail, compress session rows when they still
    exceed the budget, truncate extra session rows from the tail (keeping the
    earliest/selected session row), then pending/completed trims, an
    emergency per-string clip and finally a minimal-payload fallback.  Every
    return path from the builder/CLI passes here (payload limit reserves two
    bytes for print()'s trailing newline: LF on POSIX, CRLF on Windows).
    """
    if _payload_bytes(payload) <= limit:
        return payload

    def over():
        return _payload_bytes(payload) > limit

    verdict_session_ids = set()
    in_progress = payload.get("in_progress")
    if isinstance(in_progress, dict) and isinstance(in_progress.get("items"), list):
        for item in in_progress["items"]:
            if isinstance(item, dict) and _is_session_item(item):
                labels = item.get("flags") if isinstance(item.get("flags"), list) else []
                if "needs_verdict" in labels:
                    verdict_session_ids.add(item.get("id"))
    if _compress_pending_rows(payload):
        _disclose(payload, "pending-verdict/pending rows compressed to id+title")
    if not over():
        return payload

    _truncate_in_progress(payload, over, verdict_session_ids, allow_session=False)
    if not over():
        return payload

    if _compress_session_rows(payload):
        _disclose(payload, "session rows compressed to id+title; session marker kept")
    if not over():
        return payload
    _truncate_in_progress(payload, over, verdict_session_ids, allow_session=True)
    if not over():
        return payload

    pending = payload.get("pending")
    if isinstance(pending, dict) and isinstance(pending.get("items"), list):
        items = pending["items"]
        total = int(pending.get("total") or len(items))
        omitted = int(pending.get("omitted") or 0)
        dropped_any = False
        while items and over():
            items.pop()
            omitted += 1
            dropped_any = True
        if dropped_any:
            pending["total"] = total
            pending["omitted"] = omitted
            pending["truncated"] = True
            _disclose(payload, "pending rows truncated to budget")
    if not over():
        return payload

    available = payload.get("available_units")
    if isinstance(available, list):
        total = int(payload.get("available_total") or len(available))
        omitted = int(payload.get("available_omitted") or 0)
        dropped_any = False
        while available and over():
            available.pop()
            omitted += 1
            dropped_any = True
        if dropped_any:
            payload["available_units_truncated"] = True
            payload["available_omitted"] = omitted
            payload["available_total"] = total
            _disclose(payload, "available_units truncated to budget")
    if not over():
        return payload

    completed = payload.get("completed")
    if isinstance(completed, dict) and isinstance(completed.get("recent_units"), list):
        recent = completed["recent_units"]
        while len(recent) > 1 and over():
            recent.pop()
        if len(recent) <= 1:
            _disclose(payload, "completed.recent_units trimmed to budget")
    if not over():
        return payload

    trimmed = _clamp_strings(payload)
    payload.clear()
    payload.update(trimmed)
    _disclose(payload, "emergency per-string clip applied")
    if not over():
        return payload

    _truncate_in_progress(payload, over, verdict_session_ids, allow_session=True)
    if not over():
        return payload
    pending = payload.get("pending")
    if isinstance(pending, dict) and pending.get("items"):
        pending["omitted"] = int(pending.get("omitted") or 0) + len(pending["items"])
        pending["truncated"] = True
        pending["items"] = []
        _disclose(payload, "pending rows dropped after emergency clip")
    completed = payload.get("completed")
    if isinstance(completed, dict) and completed.pop("recent_units", None) is not None:
        _disclose(payload, "completed.recent_units dropped after emergency clip")
    if not over():
        return payload
    return _minimal_projection(payload, limit)


# ── payload assembly ────────────────────────────────────────────────────────


def _missing_governance_payload(budget_ms, started, clock):
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": _utc_now(),
        "budget_ms": budget_ms,
        "status": "governance_missing",
        "degraded": True,
        "governance_present": False,
        "message": GOVERNANCE_MISSING_MESSAGE,
        "remedy": GOVERNANCE_MISSING_REMEDY,
        "index": {
            "status": "governance_missing",
            "index_exists": False,
            "pending_rebuild": False,
            "degraded": True,
            "mode": "read_only_status",
            "data_source": "source_projection",
            "index_used_for_data": False,
        },
        "deferred": [],
        "duration_ms": max(0, int((clock() - started) * 1000)),
    }


def _unit_not_found_payload(unit_arg, active_entries, budget_ms, started, clock):
    active_ids = [_clip(entry["record"]["id"], 40) for entry in active_entries]
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": _utc_now(),
        "budget_ms": budget_ms,
        "status": "unit_not_found",
        "degraded": True,
        "unit_id": _clip(unit_arg, 80),
        "message": "未找到工作单元或任务：%s" % _clip(unit_arg, 80),
        "remedy": UNIT_NOT_FOUND_REMEDY,
        "available_units": active_ids[:10],
        "available_total": len(active_ids),
        "deferred": [],
        "duration_ms": max(0, int((clock() - started) * 1000)),
    }


def host_root_unavailable_payload(budget_ms, started, clock):
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": _utc_now(),
        "budget_ms": budget_ms,
        "status": "host_root_unavailable",
        "degraded": True,
        "message": HOST_ROOT_UNAVAILABLE_MESSAGE,
        "remedy": HOST_ROOT_UNAVAILABLE_REMEDY,
        "deferred": [],
        "duration_ms": max(0, int((clock() - started) * 1000)),
    }


def build_progress_payload(host_root, *, unit=None, budget_ms=DEFAULT_BUDGET_MS,
                           started=None, clock=None):
    """Build the read-only progress payload under the wall-clock budget."""
    clock = clock or time.monotonic
    if not isinstance(budget_ms, int) or budget_ms < 0:
        budget_ms = DEFAULT_BUDGET_MS
    started = clock() if started is None else started
    deadline = started + budget_ms / 1000.0
    root = Path(host_root).resolve()
    gov_dir = root / ".governance"

    if not gov_dir.is_dir():
        return _enforce_projection_budget(
            _missing_governance_payload(budget_ms, started, clock))

    payload = {
        "schema": REPORT_SCHEMA,
        "generated_at": _utc_now(),
        "budget_ms": budget_ms,
        "status": "ok",
    }
    deferred = []
    runtime_state = None

    def check(section):
        if clock() >= deadline:
            raise _BudgetExhausted(section)

    def remaining_ms():
        return max(0, int((deadline - clock()) * 1000))

    try:
        check("index")
        payload["index"] = _index_section(gov_dir, remaining_ms())
        check("plan")
        plan_info = scan_plan_tracker(gov_dir / "plan-tracker.md", check)
        check("runtime")
        raw_units, runtime_state = _load_runtime(gov_dir)
        records, by_id, children = _build_unit_records(raw_units)
        session_tasks = _session_tasks(root)
        active_entries = _collect_active(
            records, by_id, plan_info, session_tasks, children)
        selected = _resolve_unit(unit, records, active_entries, plan_info)
        if unit and selected is None:
            return _enforce_projection_budget(_unit_not_found_payload(
                unit, active_entries, budget_ms, started, clock))
        check("pending_questions")
        questions = _question_summary(root)
        check("goal")
        payload["goal"] = _goal_section(selected, plan_info)
        check("completed")
        payload["completed"] = _completed_section(records, plan_info)
        check("in_progress")
        payload["in_progress"] = _in_progress_section(active_entries)
        check("pending")
        payload["pending"] = _pending_section(active_entries, plan_info, questions)
        check("next")
        payload["next"] = _next_section(
            selected, active_entries, by_id, children, gov_dir)
    except _BudgetExhausted as exc:
        start = PHASES.index(exc.section) if exc.section in PHASES else len(PHASES)
        for name in PHASES[start:]:
            deferred.append({"section": name, "reason": "budget_exhausted"})
    if runtime_state == "invalid":
        _disclose(payload, "flow-unit-runtime.json unreadable; active units from plan-tracker/session only")
    payload["deferred"] = deferred
    if deferred:
        payload["partial"] = True
    payload["duration_ms"] = max(0, int((clock() - started) * 1000))
    return _enforce_projection_budget(payload)


# ── rendering ───────────────────────────────────────────────────────────────


def _short_list(values, limit=4):
    return ", ".join(str(value) for value in (values or [])[:limit])


def _render_special(status, payload):
    lines = [
        "=== Governance Progress (%s) ===" % REPORT_SCHEMA,
        "status: %s | degraded: %s | elapsed: %sms | budget: %sms" % (
            status, str(payload.get("degraded")).lower(),
            payload.get("duration_ms"), payload.get("budget_ms")),
    ]
    if payload.get("message"):
        lines.append("message: %s" % _clip(payload["message"], 160))
    if payload.get("remedy"):
        lines.append("remedy: %s" % _clip(payload["remedy"], 200))
    index = payload.get("index")
    if isinstance(index, dict):
        lines.append("index: %s | degraded: %s" % (
            index.get("status"), str(index.get("degraded")).lower()))
    if payload.get("unit_id"):
        lines.append("unit: %s" % payload.get("unit_id"))
    if payload.get("available_units"):
        lines.append("available: %s%s" % (
            ", ".join(payload["available_units"]),
            " (+%s more)" % payload["available_total"]
            if payload.get("available_total", 0) > len(payload["available_units"]) else ""))
    return lines


def format_text(payload):
    """Human one-screen view (≤40 lines; details in --format json)."""
    status = payload.get("status")
    if status in ("governance_missing", "host_root_unavailable", "unit_not_found"):
        lines = _render_special(status, payload)
    else:
        goal = payload.get("goal")
        unit_id = (goal or {}).get("unit_id") if isinstance(goal, dict) else None
        lines = [
            "=== Governance Progress (%s) ===" % REPORT_SCHEMA,
            "status: %s | unit: %s | elapsed: %sms | budget: %sms" % (
                status, unit_id or "-", payload.get("duration_ms"), payload.get("budget_ms")),
        ]
        index = payload.get("index")
        if isinstance(index, dict):
            lines.append("index: %s | degraded: %s | data_source: %s" % (
                index.get("status"), str(index.get("degraded")).lower(),
                index.get("data_source", "source_projection")))
        else:
            lines.append("index: deferred (budget_exhausted)")
        if isinstance(goal, dict):
            lines.append("goal: %s — %s" % (
                goal.get("unit_id") or "-", _clip(goal.get("unit_goal"), 120)))
            acceptance = goal.get("unit_acceptance") or (
                (goal.get("root_contract") or {}).get("acceptance") or "")
            if acceptance:
                lines.append("  acceptance: %s" % _clip(acceptance, 160))
            if goal.get("project_goal"):
                lines.append("  project goal: %s" % _clip(goal["project_goal"], 160))
        else:
            lines.append("goal: deferred (budget_exhausted)")
        completed = payload.get("completed")
        if isinstance(completed, dict):
            recent = completed.get("recent_units") or []
            lines.append("completed: units %s/%s | tasks %s/%s | recent: %s" % (
                completed.get("units_completed"), completed.get("units_total"),
                completed.get("tasks_completed"), completed.get("tasks_total"),
                _short_list([item.get("id") for item in recent], 3) or "none"))
        else:
            lines.append("completed: deferred (budget_exhausted)")
        in_progress = payload.get("in_progress")
        if isinstance(in_progress, dict):
            items = in_progress.get("items") or []
            ip_line = "in_progress: total %s | shown %s | truncated: %s | omitted: %s" % (
                in_progress.get("total"), len(items),
                str(bool(in_progress.get("truncated"))).lower(),
                in_progress.get("omitted", 0))
            if in_progress.get("omitted_pending_verdict"):
                ip_line += " | omitted_pending_verdict: %s" % \
                    in_progress["omitted_pending_verdict"]
            if in_progress.get("omitted_session_count"):
                ip_line += " | omitted_session_count: %s" % \
                    in_progress["omitted_session_count"]
            lines.append(ip_line)
            shown = items[:16]
            for item in shown:
                if item.get("compact"):
                    marker = "session, compact" if item.get("session") else "compact"
                    lines.append("  - %s (%s) — %s" % (
                        item.get("id"), marker, _clip(item.get("title"), 80)))
                    continue
                flags = ",".join(item.get("flags") or [])
                lines.append("  - %s%s [%s] phase=%s gate=%s/%s — %s | pointer: %s" % (
                    item.get("id"),
                    " (%s)" % flags if flags else "",
                    item.get("status"), item.get("phase") or "-",
                    item.get("gate") or "-", item.get("gate_status") or "-",
                    _clip(item.get("title"), 80), item.get("pointer")))
            if in_progress.get("truncated") or len(items) > len(shown):
                lines.append("  further units: loop status --json / governance-progress --format json")
        else:
            lines.append("in_progress: deferred (budget_exhausted)")
        pending = payload.get("pending")
        if isinstance(pending, dict):
            questions = pending.get("questions") or {}
            items = pending.get("items") or []
            lines.append("pending: total %s | questions %s (%s) | items shown %s | truncated: %s | omitted: %s" % (
                pending.get("total"), questions.get("total", 0),
                questions.get("state", "unknown"), len(items),
                str(bool(pending.get("truncated"))).lower(), pending.get("omitted", 0)))
            if questions.get("blocking_ids"):
                lines.append("  questions: blocking %s ids: %s" % (
                    questions.get("blocking"), _short_list(questions["blocking_ids"], 3)))
            for item in items[:6]:
                lines.append("  - [%s] %s — %s%s" % (
                    item.get("kind"), item.get("id"), _clip(item.get("title"), 80),
                    " (" + _clip(item.get("detail"), 80) + ")"
                    if item.get("detail") else ""))
            if len(items) > 6:
                lines.append("  further pending items: %s (see --format json)" % (len(items) - 6))
        else:
            lines.append("pending: deferred (budget_exhausted)")
        nxt = payload.get("next")
        if isinstance(nxt, dict):
            lines.append("next: %s" % _clip(nxt.get("action"), 200))
            lines.append("  source: %s | pointer: %s" % (
                nxt.get("source"), nxt.get("pointer")))
        else:
            lines.append("next: deferred (budget_exhausted)")
    deferred = payload.get("deferred") or []
    if deferred:
        lines.append("deferred: %s" % ", ".join(
            "%s(%s)" % (item.get("section"), item.get("reason")) for item in deferred[:4]))
        if len(deferred) > 4:
            lines.append("  further deferred: %s section(s)" % (len(deferred) - 4))
    for note in (payload.get("notes") or [])[:3]:
        lines.append("note: %s" % _clip(note, 120))
    if len(lines) > MAX_TEXT_LINES:
        lines = lines[:MAX_TEXT_LINES - 1] + [
            "… text truncated to %d lines; use --format json" % MAX_TEXT_LINES]
    return "\n".join(lines)


# ── CLI (engine wires dispatch only) ────────────────────────────────────────


def add_arguments(parser):
    """Register the subcommand's arguments (single source for engine+tests)."""
    parser.add_argument(
        "--unit", default=None, metavar="ID",
        help="Specific work-unit or task ID to lead the goal/next sections "
             "(default: session-bound active unit, else first active unit).")
    parser.add_argument(
        "--budget-ms", type=int, default=DEFAULT_BUDGET_MS,
        help="Wall-clock budget in ms (default %d). On exhaustion the finished "
             "sections are returned plus `deferred` (fail-safe)." % DEFAULT_BUDGET_MS)
    parser.add_argument(
        "--format", choices=("json", "text"), default="text",
        help="One-screen text summary (default, ≤40 lines) or machine-readable "
             "JSON projection (≤8KB).")


def _emit(payload, fmt):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if fmt == "json":
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(format_text(payload))


def cmd_governance_progress(args):
    """CLI handler wired into registry.py's command table."""
    started = time.monotonic()
    budget_ms = getattr(args, "budget_ms", DEFAULT_BUDGET_MS)
    if not isinstance(budget_ms, int) or budget_ms < 0:
        budget_ms = DEFAULT_BUDGET_MS
    fmt = getattr(args, "format", "text")
    from resolve_entry import resolve_host_root
    host_root = getattr(args, "_validated_host_root", None)
    if host_root is None:
        host_root = resolve_host_root(getattr(args, "project_root", None))
    if host_root is None:
        payload = _enforce_projection_budget(
            host_root_unavailable_payload(budget_ms, started, time.monotonic))
        _emit(payload, fmt)
        sys.exit(1)
    payload = build_progress_payload(
        Path(host_root), unit=getattr(args, "unit", None),
        budget_ms=budget_ms, started=started)
    _emit(payload, fmt)
    if payload.get("status") == "unit_not_found":
        sys.exit(2)
