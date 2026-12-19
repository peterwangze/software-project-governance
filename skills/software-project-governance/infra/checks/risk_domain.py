"""Risk-domain checks — extracted from verify_workflow.py in 0.70.0.

Scope (DEC-083 Phase 5b / ADR-016 / FEAT-009): the risk-staleness check
(Check 2) and risk-escalation check (Check 8), plus their risk-only parsing
helpers (`parse_open_risks`, `_parse_context_open_risks`), and the
REQ-145.3 / FIX-265 mitigation-closure watchdog
(`check_risk_mitigation_closure`, Check 36).

The ledger checks accept paths and the mitigation reference pattern directly.
Context projections use the project context owner by default.

See docs/architecture/ADR-016-verify-phase5-extraction-0.70.0.md for the
design and the line-number baseline used during extraction.
"""

import re
from datetime import date, datetime
from pathlib import Path

# Peer, pure module (stdlib only) — no import cycle: verify_workflow.py
# imports this domain at module load, and task_priority never imports back.
from risk_rows import display_cell, iso_day, iter_active_risks, status_bucket
from task_priority import compute_unblocked_tasks, parse_task_dependencies

_DEFAULT_INPUT = object()


def _context_readers():
    from project_context import _context_task
    from resolve_entry import package_context_file
    return package_context_file, _context_task


def _legacy_aliases():
    from hot_governance_facts import _TASK_ID_IN_REF_RE
    context_file, context_task = _context_readers()
    return (_host_ledger("risk-log.md"), _host_ledger("plan-tracker.md"),
            context_file, context_task, _TASK_ID_IN_REF_RE)


def _resolve_shared():
    """Refresh the five names exposed by an explicit call to this legacy hook."""
    global RISK_PATH, SAMPLE_PATH, _context_file, _context_task, _TASK_ID_IN_REF_RE
    RISK_PATH, SAMPLE_PATH, _context_file, _context_task, _TASK_ID_IN_REF_RE = _legacy_aliases()


def _host_ledger(filename):
    from resolve_entry import current_host_root
    return Path(current_host_root()) / ".governance" / filename


def _risk_path():
    return _host_ledger("risk-log.md")


def _plan_path():
    return _host_ledger("plan-tracker.md")


def _task_reference_pattern():
    from hot_governance_facts import _TASK_ID_IN_REF_RE
    return _TASK_ID_IN_REF_RE


def is_risk_status_open(status):
    """Unknown risk states stay active until explicitly resolved."""
    return status_bucket(status) != "closed"


def _logged_rows(risk_path=_DEFAULT_INPUT):
    path = risk_path if risk_path is not _DEFAULT_INPUT else _risk_path()
    content = path.read_text(encoding="utf-8") if path.is_file() else ""
    return iter_active_risks(content)


def _parse_context_open_risks(root, *, context_file=None, context_task=None):
    if context_file is None or context_task is None:
        context_file, context_task = _context_readers()
    path = context_file(root, ".governance/risk-log.md")
    if not path.is_file():
        return []
    return [context_task(row.id, row.description or row.id, row.status,
                          ".governance/risk-log.md", row.raw_line, kind="risk")
            for row in iter_active_risks(path.read_text(encoding="utf-8"))]


def parse_open_risks(*, risk_path=_DEFAULT_INPUT):
    """Preserve the original list of (risk ID, opening date) pairs."""
    return [(row.id, row.opened_date) for row in _logged_rows(risk_path)]


def parse_active_risks(risk_content=None, *, risk_path=_DEFAULT_INPUT):
    """Read the status view, including legacy date fields and deadline signals."""
    rows = _logged_rows(risk_path) if risk_content is None else iter_active_risks(risk_content)

    today = date.today()
    result = []
    for row in rows:
        left = row.days_left(today)
        result.append({
            "id": row.id, "opened_date": display_cell(row.opened_date),
            "description": display_cell(row.description)[:60],
            "owner": display_cell(row.owner),
            "severity": display_cell(row.severity),
            "status": display_cell(row.status),
            "status_bucket": row.bucket, "deadline": display_cell(row.deadline),
            "deadline_date": row.deadline_date.isoformat() if row.deadline_date else None,
            "deadline_kind": row.deadline_kind, "days_left": left,
            "escalation_soon": left is not None and left <= 3,
            "escalation_overdue": left is not None and left < 0,
        })
    return result


def check_risk_staleness(*, risk_path=_DEFAULT_INPUT):
    """Measure age since registration, independently of the escalation deadline."""
    today = date.today()
    result = {"total_open": 0, "stale": [], "fresh": [],
              "unknown_registration": [], "unknown_status_ids": []}
    for row in _logged_rows(risk_path):
        result["total_open"] += 1
        if row.bucket == "unknown":
            result["unknown_status_ids"].append(row.id)
        opened = iso_day(row.opened_date)
        if opened is None:
            result["unknown_registration"].append((row.id, row.opened_date))
            continue
        age = (today - opened).days
        result["stale" if age > 7 else "fresh"].append((row.id, row.opened_date, age))
    return result


def check_risk_escalation(*, risk_path=_DEFAULT_INPUT):
    """Evaluate pure ISO deadlines and disclose absent or unjudgeable dates."""
    today = date.today()
    result = {"total_open": 0, "escalation_count": 0, "escalated": [],
              "no_deadline_ids": [], "invalid_deadline_ids": []}
    for row in _logged_rows(risk_path):
        result["total_open"] += 1
        if row.deadline_kind == "none":
            result["no_deadline_ids"].append(row.id)
        elif row.deadline_kind == "invalid":
            result["invalid_deadline_ids"].append(row.id)
        elif row.deadline_date < today:
            result["escalated"].append({"risk_id": row.id, "created": row.opened_date,
                                        "deadline": row.deadline,
                                        "days_overdue": (today - row.deadline_date).days})
    result["escalation_count"] = len(result["escalated"])
    return result


def emit_risk_staleness(result):
    """Print Check 2's registration findings and return their issue count."""
    from governance_check_cli import emit_health_issue

    print(f"│  Total open risks: {result['total_open']}")
    stale = result["stale"]
    fresh = result["fresh"]
    unknown_dates = result["unknown_registration"]
    unknown_statuses = result["unknown_status_ids"]
    if stale:
        emit_health_issue("2", "WARN", f"{len(stale)} risk(s) registered more than 7 days ago:")
        for risk_id, date_str, age in stale:
            print(f"│    - {risk_id} (registered {date_str}, {age}d ago)")
    elif not unknown_dates:
        print("│  [PASS] No risks registered more than 7 days ago.")
    for risk_id, raw_date in unknown_dates:
        emit_health_issue("2", "WARN", f"{risk_id}: registration date unavailable ({raw_date or 'empty'})")
    for risk_id in unknown_statuses:
        emit_health_issue("2", "WARN", f"{risk_id}: unrecognized status, counted as active")
    if fresh:
        print(f"│  Fresh open risks ({len(fresh)}):")
        for risk_id, date_str, age in fresh:
            print(f"│    - {risk_id} ({date_str}, {age}d ago)")
    return len(stale) + len(unknown_dates) + len(unknown_statuses)


def emit_risk_escalation(result):
    """Print Check 8's deadline findings and return their issue count."""
    from governance_check_cli import emit_health_issue

    escalated = result["escalated"]
    invalid_deadlines = result["invalid_deadline_ids"]
    if escalated:
        emit_health_issue("8", "WARN", f"{len(escalated)} open risk(s) with escalation deadline passed:")
        for risk in escalated:
            print(f"│    - {risk['risk_id']}: deadline {risk['deadline']} ({risk['days_overdue']}d overdue)")
    elif not invalid_deadlines:
        print("│  [PASS] No dated open risks with passed escalation deadlines.")
    for risk_id in invalid_deadlines:
        emit_health_issue("8", "WARN", f"{risk_id}: escalation deadline is not a valid ISO date")
    if result["no_deadline_ids"]:
        print("│  Open risks without a deadline: " + ", ".join(result["no_deadline_ids"]))
    print(f"│  Total open risks: {result['total_open']}")
    return len(escalated) + len(invalid_deadlines)


# ── REQ-145.3 / FIX-265: risk mitigation closure (Check 36) ────────────────
# Watchdog for the AUDIT-145 "write a mitigation action and call it done"
# blind spot: time-based checks cannot verify that mitigation landed, so
# router RISK-003 (缓解中) / tv RISK-001 (打开) passed even with mitigation
# not landed. The closure watchdog is a CONTENT-dimension assertion: every
# risk that is NOT 已关闭 must reference tasks in the plan-tracker, and
# those tasks must be completed (or the risk carries an exemption marker).
# DEC-146 gradual path: WARN start; FAIL only on R1 + (deadline passed OR
# high severity). Fail-safe: undecidable rows / unavailable task-priority
# never produce a false FAIL.

_RISK_CLOSED_STATUS = "已关闭"
_RISK_EXEMPTION_MARKERS = ("[无任务引用]", "[跨实体]", "[流程动作]")
# Placeholder-only 关联任务 cells: treat as "no explicit reference" so the
# 缓解动作 prose fallback (secondary source) may still resolve a task id.
_RISK_NO_REF_PLACEHOLDERS = ("", "—", "-", "无")


def is_risk_status_closed(status):
    """Return True iff the risk status cell marks the risk closed (``已关闭``).

    REQ-145.3 owns its own closure predicate, deliberately SEPARATE from
    :func:`is_risk_status_open` (the canonical active set predicate for
    Check 2/8 and the FIX-270 status fast path). The closure watchdog must
    catch intermediate states (缓解中 / 缓解完成 / …) that an operational
    summary may have retired, so it asks a different question:
    "is the risk terminal-closed?" — only ``已关闭`` answers yes.
    """
    return (status or "").strip() == _RISK_CLOSED_STATUS


def _task_status_is_completed(cell):
    """Return True iff a task status cell marks the task completed (✅).

    Mirrors ``task_priority._status_is_completed`` — the ✅ leading-emoji
    rule is the single reliable completion signal; the map is rebuilt from
    the same raw status cells task-priority classifies with, so one task
    never carries two statuses.
    """
    return "✅" in (cell or "")


def _severity_is_high(severity):
    """Return True iff the 严重级别 cell is 高 or 严重 (R2 upgrade signal)."""
    sev = (severity or "").strip()
    return "严重" in sev or "高" in sev


def _mitigation_deadline_overdue(deadline_str, today):
    """Return True iff the 截止日期 cell is before today (R2 upgrade signal).

    Unparseable / empty cell → False (fail-safe: never escalate to FAIL on
    a date the check cannot read).
    """
    try:
        deadline = datetime.strptime((deadline_str or "").strip(),
                                     "%Y-%m-%d").date()
    except ValueError:
        return False
    return today > deadline


def _archive_terminal_task_statuses(plan_path):
    """FIX-412: the archive-index TASK face, as ``{task_id: status_cell}``.

    B1 rule (archive/index.md exists → archived evidence is valid): rows
    shaped ``| <task-id> | <status> | <version> | archive/tasks/... |``
    with a terminal status vocabulary. 已完成 maps to a ✅-bearing cell
    (the single completion signal ``_task_status_is_completed`` reads);
    已终止 maps to an honest non-completed cell (terminated ≠ completed —
    present in the map so the reference is no longer R3-absent, but never
    falsely completed). Missing/unreadable index → {} (never raises — the
    hot-only behavior is the exact pre-FIX-412 fallback).
    """
    try:
        path = Path(plan_path).parent / "archive" / "index.md"
        if not path.is_file():
            return {}
    except (OSError, ValueError):
        return {}
    statuses = {}
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, ValueError):
        return {}
    for raw in lines:
        line = raw.strip()
        if not line.startswith("| "):
            continue
        cells = [c.strip() for c in line.split("|")]
        # Task-face signature: 4+ raw cells, id + terminal status +
        # version + an archive/tasks/ location column (EVD/DEC index rows
        # carry different column semantics and never match this shape).
        if len(cells) < 5 or not cells[4].startswith("archive/tasks/"):
            continue
        task_id, status = cells[1], cells[2]
        if not task_id or " " in task_id:
            continue
        if status == "已完成":
            statuses[task_id] = "✅ 已归档（已完成）"
        elif status == "已终止":
            statuses[task_id] = "已归档（已终止）"
    return statuses


def _default_task_status_map(plan_path=_DEFAULT_INPUT):
    """Build ``{task_id: raw status cell}`` from task_priority (FIX-265 / F11).

    ``compute_unblocked_tasks`` keeps its internal ``status_map`` private
    (:1351), so the map is REBUILT from the returned ``PriorityReport``:
    every parsed task lands in exactly one of the completed / blocked /
    unblocked / non_executable buckets, and each TaskDep carries its raw
    ``.status`` cell. Returns None when task-priority cannot run (missing
    plan-tracker, unreadable, parse failure) — the caller then fails-safe
    the affected risks to WARN instead of guessing.

    FIX-412: the archive-index task face merges UNDER the hot table (hot
    status always wins — one task never carries two statuses), so a
    mitigation reference to a genuinely archived task resolves instead of
    R3-absent false-flagging (B1: archived evidence is valid evidence).
    """
    try:
        if plan_path is _DEFAULT_INPUT:
            plan_path = _plan_path()
        tasks = parse_task_dependencies(plan_path)
        report = compute_unblocked_tasks(tasks)
    except Exception:  # noqa: BLE001 — fail-safe: any parse failure = unavailable
        return None
    status_map = {}
    for bucket in (report.completed, report.blocked, report.unblocked,
                   report.non_executable):
        for entry in bucket:
            dep = entry.task if hasattr(entry, "task") else entry
            status_map[dep.task_id] = dep.status
    for task_id, cell in _archive_terminal_task_statuses(plan_path).items():
        status_map.setdefault(task_id, cell)
    return status_map


def _mitigation_result(result, verdict, reason):
    result["stats"]["warn_count"] = len(result["warnings"])
    result["stats"]["violation_count"] = len(result["violations"])
    result["verdict"] = verdict
    result["reason"] = reason
    return result


def check_risk_mitigation_closure(risk_content=None, task_status_map=None, *, risk_path=_DEFAULT_INPUT, plan_path=_DEFAULT_INPUT,
                                  task_id_pattern=_DEFAULT_INPUT):
    """FIX-265 / REQ-145.3 (design §3.3): Check 36 — risk mitigation closure.

    Every risk whose status is NOT ``已关闭`` must be provably closed by
    the plan-tracker: the referenced task(s) must be completed — or the row
    must carry an exemption marker.

    Signals:
      R1  WARN — non-closed risk references ≥1 task whose status is not
          completed (gradual start; DEC-146).
      R2  FAIL — R1 AND (截止日期 passed OR 严重级别 高/严重) (progressive).
      R3  WARN — referenced task id is absent from the task-status map
          (cross-entity / archived); never upgraded to FAIL.
      R4  WARN — non-closed risk with NO machine-resolvable task reference
          and NO exemption marker — content-level disclosure (router
          RISK-003 pattern), never a silent no-verdict.
      R5  skip / no-verdict — closed risk, exemption marker, ragged row,
          missing status, or undecidable.

    Parser lock (F6): risk rows are read with raw ``line.split("|")``
    parts indexes from the historical risk schema —
    parts[9]=当前状态, parts[10]=缓解动作, parts[11]=截止日期,
    parts[12]=关联任务. ``_governance_table_cells`` is deliberately NOT
    used (it strips the leading/trailing empty cells — off-by-one).

    Task-reference resolution: 关联任务列 (parts[12]) is the primary,
    machine-written source; when it yields no task id (empty/placeholder),
    the 缓解动作列 (parts[10]) prose is scanned with ``_TASK_ID_IN_REF_RE``
    (secondary), and the union is de-duplicated.

    ``task_status_map`` is an injectable ``{task_id: raw status cell}``;
    the default (``None``) rebuilds it from task-priority over the host
    plan-tracker. Unavailable task-priority → fail-safe WARN, never FAIL.

    Returns ``{verdict, reason, violations, warnings, stats}``; verdict ∈
    PASS / WARN / FAIL / no-verdict. Never raises.
    """
    result = {
        "verdict": "no-verdict",
        "reason": "",
        "violations": [],
        "warnings": [],
        "stats": {
            "risks_scanned": 0,
            "closed_skipped": 0,
            "exempted_skipped": 0,
            "ragged_skipped": 0,
            "judged": 0,
            "pass": 0,
            "warn_count": 0,
            "violation_count": 0,
        },
    }
    if task_id_pattern is _DEFAULT_INPUT:
        task_id_pattern = _task_reference_pattern()

    content = risk_content
    if content is None:
        if risk_path is _DEFAULT_INPUT:
            risk_path = _risk_path()
        if not risk_path.is_file():
            return _mitigation_result(
                result, "no-verdict", "risk-log.md not found — nothing to judge")
        try:
            content = risk_path.read_text(encoding="utf-8")
        except (IOError, OSError):
            return _mitigation_result(
                result, "no-verdict", "risk-log.md unreadable — nothing to judge")

    if task_status_map is None:
        task_status_map = _default_task_status_map(plan_path)

    today = date.today()
    for line in (content or "").split("\n"):
        line = line.strip()
        if not line.startswith("| RISK-"):
            continue
        parts = [p.strip() for p in line.split("|")]
        # Check 36 needs both mitigation and task-reference columns:
        # missing columns → undecidable row (R5), never a false judgement.
        if len(parts) < 13:
            result["stats"]["ragged_skipped"] += 1
            continue
        result["stats"]["risks_scanned"] += 1
        risk_id = parts[1]
        status = parts[9]
        mitigation = parts[10]
        deadline_str = parts[11]
        ref_cell = parts[12]
        note_cell = parts[13] if len(parts) > 13 else ""
        severity = parts[7]

        # R5: closed → skip (no residue in the advisory set).
        if is_risk_status_closed(status):
            result["stats"]["closed_skipped"] += 1
            continue
        # R5: missing/empty status → undecidable (fail-safe).
        if not (status or "").strip():
            result["stats"]["ragged_skipped"] += 1
            continue
        # R5: exemption marker → skip (no false positive on [无任务引用]/
        # [跨实体]/[流程动作] rows).
        if any(marker in mitigation or marker in ref_cell or marker in note_cell
               for marker in _RISK_EXEMPTION_MARKERS):
            result["stats"]["exempted_skipped"] += 1
            continue

        result["stats"]["judged"] += 1

        # Task references: 关联任务列 primary; 缓解动作列 prose secondary
        # (only when the primary column yields no task id). Union + dedupe.
        refs = set()
        if (ref_cell or "").strip() not in _RISK_NO_REF_PLACEHOLDERS:
            refs = set(task_id_pattern.findall(ref_cell))
        if not refs:
            refs = set(task_id_pattern.findall(mitigation or ""))

        if not refs:
            # R4 content-level disclosure (a non-closed risk whose mitigation
            # has no machine-resolvable task landing point).
            result["warnings"].append({
                "rule": "R4",
                "risk_id": risk_id,
                "task_refs": [],
                "reason": (
                    "risk {0} is not closed ('{1}') but its mitigation has no "
                    "machine-resolvable task reference (关联任务列 empty and no "
                    "FIX-/DEV- id in 缓解动作列) and no exemption marker "
                    "[无任务引用]/[跨实体]/[流程动作] — content-level disclosure, "
                    "the mitigation is not provably landed ({2})".format(
                        risk_id, status, mitigation[:80])),
            })
            continue

        # Fail-safe: task-priority unavailable → cannot verify statuses.
        if task_status_map is None:
            result["warnings"].append({
                "rule": "R1",
                "risk_id": risk_id,
                "task_refs": sorted(refs),
                "reason": (
                    "task_status_map 无法验证 — task-priority unavailable "
                    "(missing/unparseable plan-tracker); referenced task(s) "
                    "{0} cannot be confirmed completed, fail-safe WARN (never "
                    "FAIL)".format(", ".join(sorted(refs)))),
            })
            continue

        uncompleted = sorted(
            r for r in refs if r in task_status_map
            and not _task_status_is_completed(task_status_map[r]))
        absent = sorted(r for r in refs if r not in task_status_map)
        if uncompleted:
            overdue = _mitigation_deadline_overdue(deadline_str, today)
            high = _severity_is_high(severity)
            detail = ("[FAIL] risk {0} mitigation references task(s) {1} that "
                      "are not completed (status: {2})".format(
                          risk_id, ", ".join(uncompleted),
                          "; ".join("{0}={1}".format(r, task_status_map[r])
                                    for r in uncompleted)))
            if absent:
                detail += " (extra refs not found: {0})".format(", ".join(absent))
            if overdue or high:
                result["violations"].append({
                    "rule": "R2",
                    "risk_id": risk_id,
                    "task_refs": sorted(refs),
                    "deadline": deadline_str,
                    "severity": severity,
                    "reason": detail + (
                        " — deadline {0} passed AND/OR severity '{1}' — "
                        "mitigation closure overdue (progressive FAIL, "
                        "DEC-146)".format(deadline_str, severity)),
                })
            else:
                result["warnings"].append({
                    "rule": "R1",
                    "risk_id": risk_id,
                    "task_refs": sorted(refs),
                    "reason": detail + (
                        " — WARN (gradual start: no deadline/severity "
                        "escalation yet)"),
                })
        elif absent:
            # R3 cross-entity / archived reference — never upgraded to FAIL.
            result["warnings"].append({
                "rule": "R3",
                "risk_id": risk_id,
                "task_refs": absent,
                "reason": (
                    "risk {0} references task(s) {1} not found in the "
                    "task status map (cross-entity/archived) — WARN, not "
                    "FAIL (design R3)".format(risk_id, ", ".join(absent))),
            })
        else:
            result["stats"]["pass"] += 1

    if result["violations"]:
        return _mitigation_result(
            result, "FAIL",
            "{0} risk(s) with overdue/high-severity mitigation closure "
            "violation(s)".format(len(result["violations"])))
    if result["warnings"]:
        return _mitigation_result(
            result, "WARN",
            "{0} mitigation-closure warning(s), {1} judged, {2} passed".format(
                len(result["warnings"]), result["stats"]["judged"],
                result["stats"]["pass"]))
    if result["stats"]["judged"] and result["stats"]["pass"]:
        return _mitigation_result(
            result, "PASS",
            "{0} non-closed risk(s) all carry completed task "
            "references".format(result["stats"]["pass"]))
    return _mitigation_result(
        result, "no-verdict",
        "no non-closed risk with a resolvable task reference — nothing "
        "to judge")


_ARCHIVE_FAMILY_RANGE_RE = re.compile(r"\b([A-Z]+-\d+)\s*~\s*(\d+)\b")
_ARCHIVE_RANGE_SPAN_CAP = 500
_ARCHIVE_RESOLVED_STATUS = "✅ 已归档 (archive-resolved — DEC-151 豁免, FIX-294)"


def archive_corpus_files(gov_dir):
    """Enumerate the read-only archive corpus in a fixed order (FIX-294).

    index.md first, then archive/{tasks,decisions,evidence,risks}/*.md
    name-sorted. Missing directories contribute no files.
    """
    paths = [gov_dir / "archive" / "index.md"]
    for sub in ("tasks", "decisions", "evidence", "risks"):
        try:
            paths.extend(sorted(
                p for p in (gov_dir / "archive" / sub).glob("*.md")
                if p.is_file()))
        except OSError:
            continue
    return paths


def resolve_archive_task_refs(task_ids, corpus_files, display_path):
    """Resolve task ids against the archive corpus → ``{id: hit}`` (FIX-294).

    ``hit = {"source": host-relative posix path, "via": "literal"|"range",
    "token": matched text (range hits only)}``. Literal word-boundary
    occurrence is authoritative; the family-range fallback expands
    "PREFIX-001~004" notations (same prefix + numeric family, span
    capped). Missing/unreadable corpus → the id stays unresolved
    (fail-safe: the caller keeps the R3 WARN). Never raises.
    """
    resolved = {}
    pending = set(task_ids)
    corpus = []
    for path in corpus_files():
        if not pending:
            break
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
        except (IOError, OSError, UnicodeDecodeError, ValueError):
            continue
        corpus.append((path, text))
        display = display_path(path)
        for tid in sorted(pending):
            if re.search(r"\b" + re.escape(tid) + r"\b", text):
                resolved[tid] = {"source": display, "via": "literal",
                                 "token": ""}
                pending.discard(tid)
    if pending:
        for path, text in corpus:
            if not pending:
                break
            for m in _ARCHIVE_FAMILY_RANGE_RE.finditer(text):
                head, tail = m.group(1), m.group(2)
                prefix, start = head.rsplit("-", 1)
                try:
                    lo, hi = int(start), int(tail)
                except ValueError:
                    continue
                if hi < lo or hi - lo > _ARCHIVE_RANGE_SPAN_CAP:
                    continue
                family = {f"{prefix}-{str(n).zfill(len(start))}"
                          for n in range(lo, hi + 1)}
                for tid in sorted(pending & family):
                    resolved[tid] = {
                        "source": display_path(path),
                        "via": "range",
                        "token": m.group(0),
                    }
                    pending.discard(tid)
            if not pending:
                break
    return resolved


def check_risk_mitigation_closure_with_archive(
        risk_content, active_map, *, check, resolve_refs):
    """FIX-294 / AUDIT-149 N2: Check 36 with DEC-151 archive resolution.

    Two passes over the UNCHANGED FIX-265 base judgement
    (``checks.risk_domain.check_risk_mitigation_closure``):

      pass 1 — current behaviour; collect the R3 warnings' absent refs.
      pass 2 — only when ≥1 of those refs resolves against the archive
      corpus: re-run the SAME base check with the resolved ids injected
      into the task-status map as terminal (✅) entries.

    Injection is purely additive — ids already present in the ACTIVE map
    are never overridden, so R1/R2 (uncompleted / overdue-escalated)
    semantics are delegated bit-for-bit unchanged. Exempted refs are
    disclosed in ``archived_exemptions`` (``{"risk_id", "task_id",
    "source", "via", "token"}``) and are NOT counted into
    warnings/violations (DEC-151: exempt + disclose, never silent).

    Fail-closed boundaries: unresolvable refs keep the R3 WARN verbatim;
    a missing/unreadable archive corpus degrades to the pass-1 result;
    task-priority unavailable (map None) returns the base fail-safe
    result untouched (no corpus scan at all).

    Returns the base result dict extended with ``archived_exemptions``
    (list) and ``stats["archived_resolved"]`` (int). Never raises.
    """
    base = check(risk_content=risk_content, task_status_map=active_map)
    r3_warnings = [w for w in base.get("warnings", [])
                   if w.get("rule") == "R3"]
    candidates = {tid for w in r3_warnings
                  for tid in w.get("task_refs", [])}
    if not candidates or active_map is None:
        base["archived_exemptions"] = []
        base["stats"]["archived_resolved"] = 0
        return base
    resolved = resolve_refs(sorted(candidates))
    if not resolved:
        base["archived_exemptions"] = []
        base["stats"]["archived_resolved"] = 0
        return base
    exemptions = []
    for w in r3_warnings:
        for tid in sorted(w.get("task_refs", [])):
            hit = resolved.get(tid)
            if hit is not None:
                exemptions.append({
                    "rule": "R3-EXEMPT",
                    "risk_id": w["risk_id"],
                    "task_id": tid,
                    "source": hit["source"],
                    "via": hit["via"],
                    "token": hit["token"],
                })
    augmented = dict(active_map)
    for tid in resolved:
        if tid not in augmented:
            augmented[tid] = _ARCHIVE_RESOLVED_STATUS
    final = check(risk_content=risk_content, task_status_map=augmented)
    final["archived_exemptions"] = exemptions
    final["stats"]["archived_resolved"] = len(exemptions)
    return final


def emit_risk_mitigation_closure(result):
    """Print Check 36 findings and count violations and warnings."""
    from governance_check_cli import emit_health_issue
    import release_scope

    stats = result["stats"]
    # FIX-709 (G2 review N-8 / G4a I-3): statistics read the full table; a
    # scoped run marks them 全量 instead of implying the release's own set.
    scoped = release_scope.active() is not None
    marker = release_scope.full_scope_marker()
    print(f"│  Risks scanned{marker}: {stats['risks_scanned']} "
          f"(closed: {stats['closed_skipped']}, exempted: {stats['exempted_skipped']}, "
          f"ragged: {stats['ragged_skipped']}, judged: {stats['judged']}, "
          f"pass: {stats['pass']})")
    # Review R5 N-8: when the scope leaves only disclosed (no-conclusion /
    # unattributable) items, the full-run verdict line would restate counts
    # that do not belong to this scope — the per-item disclosure below is the
    # conclusion for what remains.  G4a I-3: the same holds when the scoped
    # set still has warnings but no violation — the full-run verdict (and
    # its counts) may belong to another release, so only the per-item WARN
    # lines are shown.
    disclosed_only = (
        not result["violations"] and not result["warnings"]
        and bool(result.get("no_conclusion") or result.get("unattributed")))
    if not disclosed_only and not (scoped and not result["violations"]):
        print(f"│  Verdict{marker}: {result['verdict']}")
    issue_count = 0
    if result["violations"]:
        issue_count += len(result["violations"])
        emit_health_issue("36", "FAIL", f"{len(result['violations'])} violation(s):")
        for v in result["violations"][:8]:
            print(f"│    - [{v['rule']}] {v['risk_id']}: {v['reason']}")
    if result["warnings"]:
        # FIX-709 (design 4.2): WARN never counts in a scoped release gate
        # (identity on the daily path).
        issue_count += release_scope.fail_only(
            "36", "WARN", len(result["warnings"]))
        emit_health_issue("36", "WARN", f"{len(result['warnings'])} warning(s):")
        for w in result["warnings"][:8]:
            print(f"│    - [{w['rule']}] {w['risk_id']}: {w['reason']}")
    for item in result.get("no_conclusion") or ():
        # FIX-709 (design 3/36): an unreadable task-status map is a
        # no-conclusion ERROR, never a silent WARN.  Review R5 N-4: the
        # machine marker ``no_conclusion`` is uniform with the other two
        # no-conclusion renderings; the reason names the unreadable source.
        issue_count += 1
        emit_health_issue(
            "36", "ERROR",
            f"no_conclusion — {item['risk_id']}: {item['reason']}")
    for item in result.get("unattributed") or ():
        print(f"│  [INFO] unattributed risk finding (not counted): "
              f"[{item['rule']}] {item['risk_id']}: {item['reason']}")
    if not result["violations"] and not result["warnings"]:
        if disclosed_only:
            print("│  [INFO] no in-scope risk violation/warning remains — "
                  "see the disclosed item(s) above.")
        elif scoped:
            # G4a I-3: the full-run verdict/reason may be driven by another
            # release's findings; print the scoped conclusion instead.
            print("│  [INFO] no in-scope risk violation/warning remains — "
                  "full-run statistics are marked 全量 above.")
        else:
            print(f"│  [{result['verdict']}] {result['reason']}")
    if result.get("archived_exemptions"):
        print(f"│  [EXEMPT] {len(result['archived_exemptions'])} archived-ref "
              f"exemption(s) — DEC-151 disclosure, not counted:")
        for e in result["archived_exemptions"][:8]:
            via = (f" (family range {e['token']})"
                   if e.get("via") == "range" else "")
            print(f"│    - {e['risk_id']}: {e['task_id']} resolved via archive: {e['source']}{via}")
    return issue_count
