#!/usr/bin/env python3
"""Read-only bootstrap aggregate — FEAT-033 (AUDIT-154 slice A-2, v0.84.0).

One command that answers "where am I and what is next" in a single output,
replacing the bootstrap protocol's multi-file reads + repeated verify calls
(AUDIT-154 measured 31 tool calls / 19 serial round-trips per session turn;
arch consultant P0: aggregating into one command is the precondition for
19 -> 2-4 serial steps).

Aggregated faces (single output, ≤2K token / ≤8KB projection):

* ``resolve``   — the resolve_entry envelope subset (dual-root authority,
                  DEC-096 / DEC-080; reused via import, never re-derived).
* ``migration`` — version-comparison FLAG only (active_version vs the
                  plan-tracker record). Never executes a migration.
* ``project`` / ``loops`` / ``tasks`` / ``risks`` / ``recent`` — a LEAN
                  status projection parsed line-wise from the hot governance
                  files. Configuration, overview and risk rows share pure
                  readers with the engine. Recent decisions mirror the engine's
                  date ranking. The table scanner accepts separator-validated
                  headers and blank lines inside tables.
* ``candidates``— the task-priority-analysis LIGHT path reused verbatim via
                  ``import task_priority`` (pure-stdlib peer leaf:
                  parse_task_dependencies + compute_unblocked_tasks). Empty
                  recommendations carry the structured ``empty_reason`` /
                  ``unblock_recommendation`` (REQ-110 / FIX-254) — never a
                  bare empty list.
* ``health``    — v1 contract: ``state="deferred"`` + ``pending_checks`` +
                  a ``check-governance`` next_action. NO health check has
                  run — this command never pretends it did (QR-4 禁「没查」
                  报「通过」).
* ``behavior``  — the FEAT-040 gray-release face (via ``behavior_profile``)
                  plus the FEAT-082 ``session_closure`` sub-face: the
                  ADR-021 §3.2.3 closure-rate metric in Check 42's exact
                  judgment caliber (imported pure domain functions); since
                  FEAT-083 the event collection rides the SAME shared
                  collector leaf the engine's Check 42 consumes
                  (``checks.provenance_domain`` — the disclosed engine
                  mirror is retired). A METRIC PROJECTION — health checks
                  remain deferred.
* ``next_actions`` / ``deferred`` — derived guidance and the fail-safe
                  budget disclosure.

Budget + honesty contract:

* ``--budget-ms`` (default 3000): a monotonic wall-clock deadline checked
  between build phases. On exhaustion the command returns everything
  finished so far plus a ``deferred`` list naming each section that did not
  run (``reason: "budget_exhausted"``) — fail-safe, never a guessed pass.
* Read-only and idempotent: zero ``.governance`` writes, zero git writes,
  zero subprocess dispatch, no archive/migration invocation. Two runs over
  an unchanged tree produce identical payloads modulo the declared
  volatile fields (``generated_at`` / ``duration_ms``).

Boundary (same discipline as governance_cost.py / archguard_ratchet.py):
this module MUST NOT import ``verify_workflow`` (ArchGuard R2 — zero new
reverse edges; the engine only wires dispatch). Its own import face is
stdlib-only (ArchGuard R6 cold-import budget) plus engine-free
peer leaves including ``resolve_entry`` and ``task_priority``.

Usage:
    python <plugin_home>/infra/verify_workflow.py governance-bootstrap \\
        [--budget-ms N] [--format json|text] [--profile lite|standard|strict]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from risk_rows import (iter_active_risks, iter_positional_tables as _iter_positional_tables,
                       resolve_status as _resolve_risk_status, status_bucket as _risk_status_bucket)
import resolve_entry  # peer leaf — the dual-root authority (DEC-096)
import task_priority  # peer leaf — pure dependency analysis (FIX-226)

# FEAT-146 D3 (0.104.0): compact active-unit index + shared read-only index
# status view (both engine-free peer leaves, stdlib-only at import time).
import bootstrap_compact_index
import index_status_view

REPORT_SCHEMA = "governance-bootstrap/4"

DEFAULT_BUDGET_MS = 3000
MAX_JSON_BYTES = 8192
#: print() appends "\n" (LF 1 B on POSIX, CRLF 2 B on Windows): payload limit
#: reserves both bytes so raw stdout stays ≤ MAX_JSON_BYTES on either platform.
PAYLOAD_BYTES_LIMIT = MAX_JSON_BYTES - 2
TEXT_MAX_LINES = 40
MATERIALS_IF_NEEDED = "loop materials --unit <id> [--query <terms> | --ref <ref>]"


def _behavior():
    """The gray-release resolver (FEAT-040), imported function-locally.

    ``behavior_profile`` has no CLI surface of its own — nothing on the
    engine's cold-load path needs it, because only this module's own
    ``cmd_governance_bootstrap`` calls it — so it must NOT ride the engine's
    frozen startup import face (ArchGuard R6). This is the same trade
    ``checks.dsh_boundary`` makes for its own leaf, and it keeps the frozen
    count at 199 instead of re-anchoring the ratchet for a module the
    startup path never calls. The cost is one module load on the first
    ``governance-bootstrap`` run.
    """
    import behavior_profile  # noqa: PLC0415 (deliberate: R6 startup budget)
    return behavior_profile

#: v1 health contract — deferred, never faked (QR-4).
PENDING_CHECKS = ("check-governance", "verify")
HEALTH_NEXT_ACTION = (
    "run `python <plugin_home>/infra/verify_workflow.py check-governance "
    "--summary-only` — the v1 aggregate did NOT run health checks "
    "(FEAT-033 defers quick-scan wiring; FEAT-034 owns the protocol rework)")

#: Candidate / recency caps per --profile (v1: projection detail only).
PROFILE_CAPS = {
    "lite": {"candidates": 1, "recent": 0, "overview": False},
    "standard": {"candidates": 3, "recent": 3, "overview": True},
    "strict": {"candidates": 5, "recent": 5, "overview": True},
}

#: Mirror of resolve_entry._PLAN_TRACKER_VERSION_RE (documented mirror —
#: resolve_entry cannot be the importer here either; see module docstring).
_PLAN_TRACKER_VERSION_RE = re.compile(r"工作流版本[**:\s]+(\d+\.\d+\.\d+)")

_ID_TOKEN_RE = re.compile(r"^[A-Z]+-\d+$")

class _BudgetExhausted(Exception):
    """Internal control flow: the wall-clock deadline has passed."""


#: Projection cell clip — hot-file config cells can carry long prose (live
#: dogfood stage lines are paragraph-sized); the ≤2K-token projection keeps
#: the head and marks the cut (truncation is disclosed, never fabricated).
CLIP_LIMIT = 80

#: R0 P2-1: recent topic clip limit — same 60-char budget as the engine's
#: ``parse_recent_decisions``, but applied through the DISCLOSED ``_clip``
#: marker instead of the engine's silent ``[:60]`` (declared divergence:
#: this projection never truncates silently; the engine's own silent cut is
#: upstream debt).
RECENT_TOPIC_LIMIT = 60


def _clip(value, limit=CLIP_LIMIT):
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


# ── version comparison (migration flag — flag only, never execution) ────────


def _version_tuple(version):
    """Mirror of resolve_entry._version_tuple (best-effort semver tuple)."""
    try:
        parts = [int(p) for p in str(version).split(".")]
    except (TypeError, ValueError):
        return None
    if not parts:
        return None
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def migration_flag(plan_version, active_version):
    """Pure version-comparison flag (FEAT-033 contract: 标志不执行)."""
    plan_t = _version_tuple(plan_version)
    active_t = _version_tuple(active_version)
    base = {
        "plan_version": str(plan_version or "") or None,
        "active_version": str(active_version or "") or None,
    }
    if plan_t is None or active_t is None:
        base.update({"required": False, "status": "unknown"})
        return base
    if plan_t < active_t:
        base.update({"required": True, "status": "upgrade_available"})
    elif plan_t > active_t:
        base.update({"required": False, "status": "plan_ahead"})
    else:
        base.update({"required": False, "status": "up_to_date"})
    return base


# ── lean mirrors of the engine's hot-file readers (text-in, dict-out) ────────
#
# Every reader below takes the file TEXT (pure — no I/O) and mirrors one
# engine reader's caliber. Mirrors, not imports: importing the engine is the
# ArchGuard R2 red line, and resolve_entry already established the disclosed
# mirror discipline for exactly this situation.


def _section_lines(text, section_prefix):
    """Yield lines of a `## ` section (until the next `## ` heading)."""
    inside = False
    for line in text.split("\n"):
        stripped = line.strip()
        if inside and stripped.startswith("## "):
            return
        if not inside and stripped.startswith(section_prefix):
            inside = True
            continue
        if inside:
            yield line


def parse_project_config(text):
    """Bootstrap accepts suffixed headings and strips trailing value whitespace."""
    from governance_readers import config_from_lines
    values = config_from_lines(_section_lines(text, "## 项目配置"))
    return {key: value.strip() for key, value in values.items()}


def parse_overview_row(text):
    """Bootstrap also accepts indented table rows and suffixed headings."""
    from governance_readers import overview_from_lines
    lines = _section_lines(text, "## 项目总览")
    return overview_from_lines(line.strip() for line in lines)


_RISK_UNKNOWN_DISCLOSURE_CAP = 5


def parse_risk_summary(text, today=None, *, include_rows=False):
    """Count non-closed rows, including unknown statuses, and date exceptions."""
    today = today or date.today()
    summary = {"open": 0, "escalation_overdue": 0, "escalation_soon": 0,
               "overdue_ids": [], "unknown_count": 0, "unknown_statuses": [],
               "no_deadline": 0, "invalid_deadline": 0}
    if include_rows:
        summary["rows"] = []
    for row in iter_active_risks(text):
        summary["open"] += 1
        if row.bucket == "unknown":
            summary["unknown_count"] += 1
            if len(summary["unknown_statuses"]) < _RISK_UNKNOWN_DISCLOSURE_CAP:
                summary["unknown_statuses"].append(
                    {"id": row.id, "status": _clip(row.status, 40)})
        if include_rows:
            summary["rows"].append({"id": row.id, "description": row.description or row.id,
                                    "status": row.status, "deadline": row.deadline})
        if row.deadline_kind == "none":
            summary["no_deadline"] += 1
        elif row.deadline_kind == "invalid":
            summary["invalid_deadline"] += 1
        else:
            days_left = row.days_left(today)
            if days_left < 0:
                summary["escalation_overdue"] += 1
                if len(summary["overdue_ids"]) < 3:
                    summary["overdue_ids"].append(row.id)
            if days_left <= 3:
                summary["escalation_soon"] += 1
    return summary


def parse_recent_decisions(text, limit=3):
    """Mirror of verify_workflow.parse_recent_decisions (date-ranked).

    FIX-270 R0 F2 caliber: document order is NOT time order; rows rank by
    their 日期 cell then the numeric ID suffix. A row with no parseable
    date sorts oldest — it cannot masquerade as "recent".

    R0 P2-1: the topic mirrors the engine's PER-ROW fallback (主题 cell,
    else the 决策内容 cell) and is clipped through the DISCLOSED ``_clip``
    marker — a declared divergence from the engine's silent ``[:60]`` (see
    ``RECENT_TOPIC_LIMIT``).
    """
    rows = []
    for header, rows_cells in _iter_positional_tables(text):
        if "编号" not in header:
            continue
        id_pos = header.index("编号")
        date_pos = header.index("日期") if "日期" in header else None
        topic_pos = header.index("主题") if "主题" in header else None
        content_pos = (header.index("决策内容")
                       if "决策内容" in header else None)
        if topic_pos is None and content_pos is None:
            continue
        width = max(p for p in (id_pos, date_pos, topic_pos, content_pos)
                    if p is not None)
        for cells in rows_cells:
            if len(cells) <= width:
                continue
            rid = cells[id_pos].strip()
            if not _ID_TOKEN_RE.match(rid):
                continue
            dtext = cells[date_pos].strip() if date_pos is not None else ""
            topic_cell = (cells[topic_pos].strip()
                          if topic_pos is not None else "")
            content_cell = (cells[content_pos].strip()
                            if content_pos is not None else "")
            rows.append({
                "id": rid,
                "date": dtext,
                "topic": _clip(topic_cell or content_cell,
                               RECENT_TOPIC_LIMIT),
            })

    def _sort_key(rec):
        parsed = None
        if rec["date"] and rec["date"] != "—":
            try:
                parsed = date.fromisoformat(rec["date"][:10])
            except ValueError:
                parsed = None
        m = _ID_TOKEN_RE.match(rec["id"])
        id_num = int(m.group(0).split("-")[1]) if m else 0
        if parsed is None:
            return (False, date.min, -1)  # 无日期 → 最旧，不可冒充"最近"
        return (True, parsed, id_num)

    rows.sort(key=_sort_key, reverse=True)
    return rows[:limit]


def plan_tracker_version(text):
    """Mirror of resolve_entry's plan-tracker version extraction."""
    m = _PLAN_TRACKER_VERSION_RE.search(text or "")
    return m.group(1) if m else None


# ── session-closure metric (FEAT-082, ADR-021 §3.2.3 B4′) ───────────────────
#
# FEAT-083: BOTH halves — the judgment caliber AND the event collection —
# are single-sourced by IMPORT from the pure check-domain leaf
# ``checks.provenance_domain`` (``session_closure_rate`` + the shared
# ``collect_session_closure_events`` core; ``classify_observation_face``
# from the peer ``checks.loop_gate_processor``). The FEAT-082 disclosed
# engine mirror is retired (zero second implementation —
# review-FEAT-082-CODE-R0 §6.3 / DEC-302 附带勘误); all imports stay
# FUNCTION-LOCAL — same ArchGuard R6 discipline as ``_behavior`` — so this
# module's cold-load import face stays stdlib + the two peer leaves.


def session_closure_face(gov_dir, today=None):
    """The ``behavior.session_closure`` sub-face (FEAT-082 / ADR-021
    §3.2.3 B4′).

    Judgment caliber = Check 42's, single-sourced via the imported pure
    domain functions (rate + 违规前置归零 + compliant + SKIP 分态); since
    FEAT-083 the event collection rides the SAME shared collector the
    engine's Check 42 consumes (``checks.provenance_domain`` — the
    FEAT-082 disclosed mirror is retired, zero second implementation).
    Honesty contract: this is a METRIC PROJECTION — presenting values
    here does NOT mean any health check ran (``health.state`` stays
    ``deferred``; the ``source`` field says so). An orchestration
    fallback nulls every metric field and discloses the anomaly: numbers
    off a broken/partial read never masquerade as measured (CR-R1-2).
    """
    from checks.provenance_domain import (
        collect_session_closure_events,
        session_closure_rate,
    )
    from checks.loop_gate_processor import (
        SKIP_ORCHESTRATION_FALLBACK,
        classify_observation_face,
    )

    events, window_note, face_state = collect_session_closure_events(
        gov_dir, today=today)
    rate = session_closure_rate(events)
    skip = classify_observation_face(
        rate["problems_raised"], rate["deferred_detections"],
        face_state["anomaly"])
    face = {
        "session_closure_rate": rate["session_closure_rate"],
        "deferred_detections": rate["deferred_detections"],
        "problems_raised": rate["problems_raised"],
        "closed": rate["closed"],
        "compliant": rate["compliant"],
        "skip_kind": skip["skip_kind"] if skip else None,
        "skip_reason": _clip(skip["reason"], 96) if skip else None,
        "window": ("session" if window_note.startswith("window=session")
                   else "daily-aggregate"),
        # F-P3-3 (review-FEAT-082-CODE-R0 §五): window_note carries its own
        # WIDER clip so the 按日聚合 degradation note keeps the full ADR
        # anchor — the shared 96 cut truncated it mid-「ADR-021 §3.…」.
        "window_note": _clip(window_note, 160),
        "source": ("check-42-caliber metric (FEAT-082 / ADR-021 §3.2.3 "
                   "B4′); projection only — health checks NOT run"),
    }
    if skip and skip["skip_kind"] == SKIP_ORCHESTRATION_FALLBACK:
        # F-P3-1: constant judgment, not the string literal (same caliber
        # as Check 42's own SKIP_FALLBACK_42 import). Check 42's own
        # fallback branch presents no rate either; the anomaly dict
        # carries the disclosed cause.
        face.update({
            "session_closure_rate": None,
            "deferred_detections": None,
            "problems_raised": None,
            "closed": None,
            "compliant": None,
            "anomaly": {
                "kind": str(face_state["anomaly"].get("kind", "")),
                "reason": _clip(face_state["anomaly"].get("reason", ""), 96),
            },
        })
    return face


def _format_session_closure_line(closure):
    """One-line text rendering (the FEAT-040 behavior-line convention)."""
    if not closure:
        return None
    note = closure.get("window_note") or ""
    if closure.get("skip_kind"):
        return "session-closure: SKIP(%s) — %s | %s" % (
            closure["skip_kind"], closure.get("skip_reason") or "", note)
    return ("session-closure: rate %.0f%% closed %s/%s deferred %s | %s"
            % (closure["session_closure_rate"] * 100,
               closure["closed"], closure["problems_raised"],
               closure["deferred_detections"], note))


# ── candidates: the task-priority-analysis light path (reused verbatim) ─────


def _candidate_items(report, cap):
    items = []
    for task in list(report.recommended_next)[:cap]:
        items.append({
            "task_id": task.task_id,
            "priority": task.priority,
            "status": _clip(task.status, 40),
            "target_version": _clip(task.target_version, 20),
            "deps_satisfied": True,
            "reason": "dependency-satisfied; ranked by "
                      "task-priority-analysis (priority, target version)",
        })
    return items


def _candidate_empty(report):
    """Structured empty-reason face (REQ-110 — never a bare empty list)."""
    out = {"items": [], "source": "task-priority-analysis(light)"}
    if report.empty_reason:
        reason = dict(report.empty_reason)
        for key in ("message", "nearest_action"):
            if reason.get(key):
                reason[key] = _clip(reason[key], 160)
        out["empty_reason"] = reason
    if report.unblock_recommendation is not None:
        rec = report.unblock_recommendation
        out["unblock_recommendation"] = {
            "root_task_id": rec.root_task_id,
            "root_kind": rec.root_kind,
            "downstream_count": rec.downstream_count,
            "reason": _clip(rec.reason, 160),
        }
    if report.cycle_warning:
        out["cycle_warning"] = True
    return out


def candidates_face(plan_text, cap):
    """Run the light tpa path and shape the candidates projection."""
    tasks = task_priority.parse_task_dependencies(plan_text)
    report = task_priority.compute_unblocked_tasks(tasks)
    face = _candidate_empty(report)
    face["items"] = _candidate_items(report, cap)
    face["analysis"] = {
        "total": report.total,
        "completed": len(report.completed),
        "unblocked": len(report.unblocked),
        "blocked": len(report.blocked),
        "non_executable": len(report.non_executable),
    }
    return face, report


def task_stats_face(report):
    """Task stats derived from the SAME light parse (one fact read)."""
    in_progress = 0
    p0_pending = 0
    for task in list(report.completed) + list(report.unblocked) \
            + [b.task for b in report.blocked] + list(report.non_executable):
        status = task.status or ""
        if ("进行中" in status) or status.strip().startswith("🔄"):
            in_progress += 1
        if task.priority == "P0" and not task.is_completed():
            p0_pending += 1
    return {
        "total": report.total,
        "completed": len(report.completed),
        "unblocked": len(report.unblocked),
        "blocked": len(report.blocked),
        "non_executable": len(report.non_executable),
        "in_progress": in_progress,
        "p0_pending": p0_pending,
        "source": "plan-tracker task tables (task-priority light parse)",
    }


# ── orchestration (the only I/O-bearing path: the cmd entry below) ──────────


@dataclass
class _Builder:
    """Phase orchestrator with the wall-clock budget check between phases."""

    deferred: list = field(default_factory=list)
    deadline: float = 0.0

    def check_budget(self, section):
        if time.monotonic() >= self.deadline:
            self.defer(section)

    def defer(self, section):
        self.deferred.append({"section": section, "reason": "budget_exhausted"})
        raise _BudgetExhausted()


_IN_SCOPE = "product_code_completed_tasks_in_scope"
_OUT_OF_SCOPE = "product_code_completed_tasks_out_of_scope"
_NO_PRODUCT_IN_SCOPE = "有产品代码证据，但没有生效日及之后的产品代码证据行可查"


def _project_product_scope(plan_path, plan_text, units, builder):
    """Use Check 19's scope rules on this host, without scanning review coverage."""
    from archive_indexing import evidence_archive_files
    from change_triage import completed_task_ids
    from checks import review_domain
    from checks.evidence_domain import _is_audit_or_review_type
    from governance_readers import split_governance_table_row

    gov_dir = plan_path.parent
    builder.check_budget("project.product_code_scope")
    try:
        cutoff, error = review_domain._project_review_effective_date(plan_path, plan_text, deadline=builder.deadline)
    except review_domain.ReviewScopeDeadline:
        builder.defer("project.product_code_scope")
    builder.check_budget("project.product_code_scope")
    if error:
        return None, error

    def budgeted_lines(stream):
        while True:
            builder.check_budget("project.product_code_scope")
            line = stream.readline()
            if not line:
                return
            yield line

    def rows():
        hot = gov_dir / "evidence-log.md"
        for path in (hot, *evidence_archive_files(gov_dir / "archive" / "evidence")):
            builder.check_budget("project.product_code_scope")
            try:
                with path.open(encoding="utf-8") as stream:
                    yield from review_domain._scope_evidence_rows(
                        budgeted_lines(stream), split_governance_table_row
                    )
            except UnicodeError as exc:
                raise ValueError(f"{path}: {exc}") from exc

    completed = completed_task_ids(plan_text, gov_dir, units, plan_path=plan_path)
    _, _, stats = review_domain._product_evidence_window(rows(), completed, cutoff, _is_audit_or_review_type)
    builder.check_budget("project.product_code_scope")
    counts = {key: stats[key] for key in (_IN_SCOPE, _OUT_OF_SCOPE)}
    idle = stats[_IN_SCOPE] == 0 and stats["product_code_evidence_hits"] > 0
    return counts, _NO_PRODUCT_IN_SCOPE if idle else None


def _build_payload(
    host_root, envelope, budget_ms, profile, started, *,
    include_session_closure=True, include_wip=False, include_pending_questions=False,
    include_review_pins=True,
):
    caps = PROFILE_CAPS[profile]
    payload = {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds").replace("+00:00", "Z"),
        "budget_ms": budget_ms,
        "profile": profile,
        "resolve": envelope,
        "materials_if_needed": MATERIALS_IF_NEEDED,
    }

    gov_dir = host_root / ".governance"
    gov_present = gov_dir.is_dir()
    payload["governance"] = {
        "present": gov_present,
        "status": "ok" if gov_present else "governance_missing",
    }
    if not gov_present:
        # Missing .governance/ is a legal first run (scenario A/B): explicit
        # structured status + remedy, never an empty silent set.  next_actions
        # keeps its original slots (design §2.1).
        payload["governance"]["message"] = index_status_view.GOVERNANCE_MISSING_MESSAGE
        payload["governance"]["remedy"] = index_status_view.GOVERNANCE_MISSING_REMEDY
    plan_path = gov_dir / "plan-tracker.md"
    builder = _Builder(deadline=started + budget_ms / 1000.0)

    plan_error = None
    try:
        plan_text = plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        plan_error = str(exc)
        plan_text = _read_text(plan_path)

    try:
        # Cold-import warm-up BEFORE the first budget checkpoint (same
        # contract as the pre-D3 code where these imports preceded the
        # first check): module import cost must not consume the wall-clock
        # budget of the build phases.
        from governance_readers import loop_state, project_name
        import governance_progress  # noqa: F401 (warm-up)
        if gov_present:
            try:
                import governance_index  # noqa: F401 (warm-up)
            except Exception:
                pass
        # FEAT-146 D3 (design §2.2): active_index + index sit BEFORE the
        # expensive loops receipt validation so the compact index survives
        # budget pressure; both are read-only source projections / status
        # reads (never build or refresh an index).
        builder.check_budget("active_index")
        payload["active_index"] = bootstrap_compact_index.active_index_section(
            host_root, gov_dir, governance_missing=not gov_present,
            check=lambda _section: builder.check_budget("active_index"))
        builder.check_budget("index")
        if gov_present:
            remaining_ms = max(
                0, int((builder.deadline - time.monotonic()) * 1000))
            payload["index"] = index_status_view.index_section(
                gov_dir, remaining_ms,
                max_budget_ms=index_status_view.INDEX_STATUS_DEFAULT_MAX_BUDGET_MS)
        else:
            payload["index"] = index_status_view.map_index_status(
                {"status": "governance_missing"})
        builder.check_budget("loops")
        loops = loop_state(host_root, latest_learning_only=True, include_wip=include_wip)
        if include_review_pins:
            try:
                from review_record import review_pin_inventory_summary
                loops["review_pins"] = review_pin_inventory_summary(host_root)
            except Exception as exc:  # inventory failure is a disclosure, never a bootstrap failure
                loops["review_pins"] = {"complete": False,
                                        "reason": f"review pin inventory unavailable: {exc}"}
        payload["loops"] = loops
        from task_row_mutations import reconcile_tasks

        if hints := reconcile_tasks(plan_text, loops["units"]):
            payload["task_row_reconciliation"] = next(iter(hints.values()))
        has_open_units = any(unit["runtime_status"] != "completed" for unit in loops["units"])
        builder.check_budget("project")
        config = parse_project_config(plan_text)
        project = {
            "name": _clip(project_name(plan_text, config, host_root)),
            "profile": _clip(config.get("Profile", "")),
            "trigger_mode": _clip(config.get("触发模式", "")),
            "permission_mode": _clip(config.get("操作权限模式")
                                     or config.get("permission_mode", "")),
            "workflow_version": _clip(config.get("工作流版本", "")),
        }
        if caps["overview"] and not has_open_units:
            overview = parse_overview_row(plan_text)
            project["overview"] = {key: overview[key] for key in ("project", "latest_retro") if key in overview}
        payload["project"] = project
        builder.check_budget("project.product_code_scope")
        note = plan_error or (loops.get("message") if loops["state"] == "invalid" else None)
        counts = None
        if not note:
            try:
                counts, note = _project_product_scope(plan_path, plan_text, loops["units"], builder)
            except (OSError, ValueError) as exc:
                note = str(exc)
        project.update(counts or {_IN_SCOPE: None, _OUT_OF_SCOPE: None})
        if note:
            payload.setdefault("notes", []).append(note if counts else f"产品审查范围未知：{note}")

        if plan_text and not has_open_units and loops["state"] != "invalid":
            builder.check_budget("tasks")
            face, report = candidates_face(plan_text, caps["candidates"])
            payload["tasks"] = task_stats_face(report)
            payload["candidates"] = face

        builder.check_budget("risks")
        risk_text = _read_text(gov_dir / "risk-log.md")
        payload["risks"] = parse_risk_summary(risk_text)

        builder.check_budget("migration")
        payload["migration"] = migration_flag(
            plan_tracker_version(plan_text), envelope["active_version"])

        if caps["recent"] and not has_open_units:
            builder.check_budget("recent")
            decision_text = _read_text(gov_dir / "decision-log.md")
            payload["recent"] = {
                "decisions": parse_recent_decisions(decision_text,
                                                    limit=caps["recent"]),
            }

    except _BudgetExhausted:
        # If the very first D3 phase (active_index) was deferred, index never
        # ran either: disclose it in deferred too (fail-safe, design §1.4).
        if (builder.deferred
                and builder.deferred[-1].get("section") == "active_index"):
            builder.deferred.append(
                {"section": "index", "reason": "budget_exhausted"})

    payload["health"] = _health_face()
    payload["behavior"] = _behavior().behavior_face(
        plan_tracker_text=plan_text)
    # FEAT-082 (ADR-021 §3.2.3 B4′): the closure metric rides the behavior
    # face as ONE new key. It does governance-file I/O, so it takes its own
    # budget check — on exhaustion the section lands in ``deferred``
    # (fail-safe disclosure), never a guessed metric.
    if include_session_closure:
        try:
            builder.check_budget("behavior.session_closure")
            payload["behavior"]["session_closure"] = session_closure_face(gov_dir)
        except _BudgetExhausted:
            pass
    if include_pending_questions:
        from checks.question_checks import empty_pending_questions, pending_questions_summary

        try:
            builder.check_budget("pending_questions")
            questions = pending_questions_summary(host_root)
            builder.check_budget("pending_questions")
        except _BudgetExhausted:
            questions = empty_pending_questions("unavailable")
        payload["pending_questions"] = questions
    payload["next_actions"] = _next_actions(payload, envelope)
    payload["deferred"] = builder.deferred
    payload["duration_ms"] = int((time.monotonic() - started) * 1000)
    return payload


def _health_face():
    return {
        "state": "deferred",
        "reason": "v1 contract (FEAT-033): quick-scan four-state wiring is "
                  "deferred — no health check has been executed here",
        "pending_checks": list(PENDING_CHECKS),
        "next_action": HEALTH_NEXT_ACTION,
    }


def _next_actions(payload, envelope):
    actions = []
    if command := payload.get("task_row_reconciliation"):
        actions.append(f"对齐任务行：{command}")
    loops = payload.get("loops", {})
    if loops.get("state") in {"invalid", "empty"}:
        actions.append(loops["message"])
    if envelope["scenario_hint"] in ("A", "B"):
        actions.append("运行 /governance 完成初始化或接入（scenario %s）"
                       % envelope["scenario_hint"])
    migration = payload.get("migration") or {}
    if migration.get("required"):
        actions.append(
            "项目固定 %s，安装版本 %s。只读查询直接答复；已有适用裁决则沿用。"
            "恢复或交付依赖尚未决定的版本时，用当前单元已有的变更影响、写入目标和回退办法，"
            "立即调用宿主提问工具，让用户选择保留项目版本或升级。仅缺决定所需事实时，"
            "在当前项目或已解析安装根内定向查证一次；仍缺则询问该事实。升级确认前零写入。"
            % (migration["plan_version"], migration["active_version"]))
    risks = payload.get("risks") or {}
    if risks.get("escalation_overdue"):
        actions.append("处理逾期风险升级线：%s"
                       % ", ".join(risks.get("overdue_ids") or []))
    if (payload.get("health") or {}).get("state") == "deferred":
        actions.append("运行 check-governance 获取健康四态（本命令 v1 未接线）")
    candidates = payload.get("candidates") or {}
    if candidates.get("items"):
        top = candidates["items"][0]
        actions.append("从候选开始：%s（%s）"
                       % (top["task_id"], top["priority"]))
    elif candidates.get("empty_reason"):
        reason = candidates["empty_reason"]
        actions.append("无就绪候选：%s — %s"
                       % (reason.get("kind"),
                          reason.get("nearest_action") or reason.get(
                              "message", "")))
    resolution = payload.get("resolve") or {}
    hooks = resolution.get("hooks_installed") or {}
    if hooks and not all(hooks.values()):
        if resolution.get("diagnostic"):
            actions.append("按 resolve.diagnostic 核实宿主的 Git hooks 目录。")
        else:
            actions.append("安装缺失的治理 git hooks。使用 git rev-parse --git-path hooks 核实该项目的目标目录。")
    # The rollout switch outranks every other hint when it is engaged: an
    # operator who forgot that a rollback is active must learn it FIRST (the
    # cap below could otherwise drop the line entirely).
    rollback = _behavior().next_action_line(payload.get("behavior"))
    if rollback:
        actions.insert(0, rollback)
    # R0 P1-2: the other half of the same intent — a value outside the
    # vocabulary is ignored (never guessed) and the JSON face carries it only
    # as data (`behavior.invalid`), which a fast-path consumer never reads.
    # Advisory hints such as the deferred-health line could push it past the
    # cap, so it takes the slot right after the rollback hint (or the head).
    if (payload.get("behavior") or {}).get("invalid"):
        actions.insert(1 if rollback else 0, _invalid_behavior_action())
    return actions[:5]


def _invalid_behavior_action():
    """The R0 P1-2 signal: the switch was set to a value outside its vocabulary.

    ``resolve_behavior_profile`` never guesses such a value (it falls through to
    the next arm), but without this line the only trace on the JSON fast path
    would be the ``behavior.invalid`` datum — a consumer that reads
    ``next_actions`` alone would never learn that its rollback did NOT take
    effect. The asymmetry that makes this a defect: the legacy-engaged case has
    always carried a first-class action line. The wording is owned by
    ``behavior_profile`` (same single-source discipline as
    ``next_action_line``), so a test names the constant, not a substring.
    """
    return _behavior().INVALID_VALUE_ACTION


def _read_text(path):
    """UTF-8 read that never raises (missing/unreadable → empty text)."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ── projection budget clamp (R0 P2-3: the ≤8KB promise gets a hard guard) ───


#: Emergency per-string ceiling for the last-resort clamp stage.
_EMERGENCY_CLIP = 120

_PROJECTION_CLAMP_NOTE = (
    "projection clamp (≤8KB output budget): %s")


def _payload_bytes(payload):
    """Compact serialized size of the JSON face (the ≤8KB promise's unit)."""
    return bootstrap_compact_index.payload_bytes(payload)


def _clamp_strings(node, limit=_EMERGENCY_CLIP):
    """Recursive disclosed clip of every string leaf (deterministic walk)."""
    if isinstance(node, str):
        return _clip(node, limit)
    if isinstance(node, list):
        return [_clamp_strings(item, limit) for item in node]
    if isinstance(node, dict):
        return {key: _clamp_strings(value, limit)
                for key, value in node.items()}
    return node


def _unit_recovery_order(unit):
    if unit.get("state") == "invalid":
        return 0
    if unit.get("runtime_status") in ("completed", "withdrawn"):
        return 3
    if (unit.get("return_to") or unit.get("blockers") or unit.get("fuse_tripped")
            or unit.get("runtime_status") == "blocked" or unit.get("gate_status") in ("failed", "blocked", "escalated")):
        return 1
    return 2


def _unit_preview(unit):
    """Bound variable-length fields while retaining evidence for the next action."""
    preview = dict(unit)
    for key in ("title", "goal", "acceptance", "next_action"):
        if preview.get(key):
            preview[key] = _clip(preview[key], 100)
    for key in ("blockers", "waiting_on", "open_children", "dependencies", "evidence_refs"):
        preview[key] = [_clip(value, 80) for value in preview[key][-2:]]
    for key in ("last_review", "previous_review", "return_to"):
        if preview.get(key):
            preview[key] = _clamp_strings(preview[key], 100)
    if intent := preview.get("intent"):
        preview["intent"] = {
            "basis": _clip(intent["basis"], 100), "source": _clip(intent["source"], 80),
            "prior_art": [_clip(ref, 60) for ref in intent["prior_art"][:2]],
        }
    if contract := preview.get("root_contract"):
        preview["root_contract"] = {k: _clip(contract[k], 90) for k in ("unit", "intent", "source", "acceptance")}
        preview["root_contract"].update(revision=contract["revision"],
            criteria={_clip(k, 40): _clip(v, 60) for k, v in list(contract["criteria"].items())[:3]},
            revisions=[{k: _clip(str(event[k]), 60) for k in ("id", "kind", "reason", "evidence") if k in event}
                       for event in contract["revisions"][-1:]])
    if entries := preview.get("learning"):
        preview["learning"] = []
        for entry in entries:
            brief = dict(entry)
            for key in ("observation", "action", "validation", "evidence", "evidence_issue"):
                if brief.get(key):
                    brief[key] = _clip(brief[key], 80)
            if check := brief.get("revalidation"):
                brief["revalidation"] = {k: _clip(str(check[k]), 60) for k in ("status", "candidate", "reason")}
                brief["revalidation"]["evidence_ref"] = check["evidence_ref"]
                brief["revalidation"]["criteria"] = [_clip(k, 40) for k in check["criteria"][:3]]
            preview["learning"].append(brief)
    return preview


def _trim_unit_preview(preview):
    """Second-pass trim when the single kept unit still overflows the budget."""
    for key in ("previous_review", "intent", "last_review"):
        if preview.get(key):
            preview[key] = _clamp_strings(preview[key], 32)
    if preview.get("learning"):
        preview["learning"] = [
            {key: item[key] for key in ("id", "kind", "action", "evidence_issue", "revalidation") if key in item}
            for item in preview["learning"]
        ]
    return preview


def _enforce_projection_budget(payload, limit=PAYLOAD_BYTES_LIMIT):
    """Hard output-side clamp behind the ≤8KB projection promise (R0 P2-3).

    The build phases cap list lengths but not cell sizes: live overview rows
    carry KB-sized prose cells and ``resolve.diagnostic`` is a pass-through,
    so the serialized face was bounded only by hope. Deterministic staged
    trims, each disclosed in ``notes`` (a cut is never silent):

      ① ``resolve.diagnostic`` clipped to 200 chars;
      ② the ``project.overview`` row dropped (the live bloat source);
      ③ candidate items trimmed to the first;
      ④ pending_questions / disclosures / review_pins / loops.units trims
         (bootstrap legacy faces, at least one recoverable unit kept);
      ⑤ D3 active_index staged compression/truncation (design §1.3 steps 2–5:
         pending-verdict rows compressed to id+title, then tail truncation,
         session-first pending-verdict omission, extra session omission —
         total/omitted/truncated/omitted_* always disclosed);
      ⑥ emergency per-string clip (``_clamp_strings``);
      ⑦ D3 minimal payload keeping the active_index summary + priority rows.

    Idempotent: only content decides (never the clock) — two runs over an
    unchanged tree make the same trim decisions.  ``limit`` defaults to
    ``MAX_JSON_BYTES - 2`` (LF/CRLF trailing newline reserved).
    """
    if _payload_bytes(payload) <= limit:
        return payload
    notes = list(payload.get("notes") or [])

    def over():
        return _payload_bytes(payload) > limit

    def disclose(detail):
        notes.append(_PROJECTION_CLAMP_NOTE % detail)
        payload["notes"] = notes

    resolve = dict(payload.get("resolve") or {})
    if resolve.get("diagnostic"):
        resolve["diagnostic"] = _clip(resolve["diagnostic"], 200)
        payload["resolve"] = resolve
        disclose("resolve.diagnostic clipped")
    if not over():
        return payload

    project = dict(payload.get("project") or {})
    if project.pop("overview", None) is not None:
        payload["project"] = project
        disclose("project.overview row dropped")
    if not over():
        return payload

    candidates = dict(payload.get("candidates") or {})
    items = candidates.get("items") or []
    if len(items) > 1:
        candidates["items"] = items[:1]
        payload["candidates"] = candidates
        disclose("candidates trimmed to the first item")
    if not over():
        return payload

    questions = payload.get("pending_questions") or {}
    if "by_state" in questions:
        payload["pending_questions"] = {key: questions[key] for key in ("state", "total", "blocking")}
        disclose("pending_questions reduced to state, total and blocking")
    if not over():
        return payload

    loops = payload.get("loops") or {}
    disclosures = loops.get("disclosures") or []
    if any(isinstance(item, dict) and item.get("items") for item in disclosures):
        for item in disclosures:
            if isinstance(item, dict) and item.get("items"):
                item["items"] = []
                item["items_truncated"] = True
        disclose("loops.disclosures items dropped; run review-pins --status for details")
    if not over():
        return payload

    pins = loops.get("review_pins")
    if isinstance(pins, dict) and any(
            key in pins for key in ("unprotected_records", "missing_records")):
        for key in ("unprotected_records", "missing_records"):
            pins.pop(key, None)
        disclose("loops.review_pins record lists dropped; run review-pins --status for details")
    if not over():
        return payload

    units = loops.get("units") or []
    ordered_units = []
    if units:
        if len(loops.get("issues", [])) > 1:
            loops["issues"] = loops["issues"][:1]
            disclose("first evidence issue shown; check the affected unit with loop status --unit <id> --json")
        original_count = len(units)
        # Review R11 N-6: add to the omitted count an active release scope
        # already set (units outside the closure) instead of overwriting it,
        # so a budget trim never hides those units from the disclosure.
        loops["omitted_units"] = (loops.get("omitted_units") or 0) + original_count
        loops["units"] = []
        disclose("work unit text and lists shortened; use loop status --unit <id> --json for the selected unit")
        ordered_units = sorted(units, key=_unit_recovery_order)
        for unit in ordered_units:
            preview = _unit_preview(unit)
            loops["units"].append(preview)
            loops["omitted_units"] -= 1
            if over() and len(loops["units"]) == 1:
                # Keep an actionable first unit even when its history or references
                # would otherwise displace the unit itself from a full bootstrap.
                _trim_unit_preview(preview)
            if over():
                loops["units"].pop()
                loops["omitted_units"] += 1
                break
        if not over():
            return payload
    if loops.get("issues"):
        loops["issues"] = loops["issues"][:1]

    # Step 1 invariant (design §1.3): keep at least one recoverable unit.
    # When the loops preview was cleared because the base payload (including
    # active_index) was over budget, restore the best recovery-order unit
    # BEFORE the active_index stages so steps 2–5 make room for it.
    restored_unit = False
    active_section = payload.get("active_index")
    if (ordered_units and not loops.get("units")
            and isinstance(active_section, dict) and active_section.get("items")):
        preview = _trim_unit_preview(_unit_preview(ordered_units[0]))
        loops["units"] = [preview]
        loops["omitted_units"] = max(
            0, int(loops.get("omitted_units") or 0) - 1)
        restored_unit = True

    # ⑤ D3 active_index compression/truncation stages (design §1.3 steps
    # 2–5).  Notes are appended verbatim (no clamp prefix) so the disclosed
    # texts match the design contract.
    def disclose_active(detail):
        if detail not in notes:
            notes.append(detail)
        payload["notes"] = notes

    bootstrap_compact_index.enforce_active_index_budget(
        payload, limit, disclose=disclose_active)
    if restored_unit and over():
        # Even after the active_index stages the restored unit does not fit:
        # drop it back and keep the disclosed omission count consistent.
        loops["units"] = []
        loops["omitted_units"] = int(loops.get("omitted_units") or 0) + 1
    if not over():
        return payload

    saved_notes = list(notes)
    payload.pop("notes", None)
    trimmed = _clamp_strings(payload)
    payload.clear()
    payload.update(trimmed)
    notes = saved_notes
    disclose("emergency per-string clip applied")
    if not over():
        return payload
    return bootstrap_compact_index.minimal_payload(payload, limit)


# ── rendering ────────────────────────────────────────────────────────────────


def format_loop_lines(loops, *, limit=None):
    """Render the same current gate, evidence, relationships and recovery action in text clients."""
    lines = []
    units = loops.get("units", ())
    visible_units = units if limit is None else sorted(units, key=_unit_recovery_order)[:limit]
    detailed = limit is None and len(visible_units) == 1

    def brief(value, size=160):
        return _clip(" ".join(str(value).split()), size)

    def criteria_text(criteria):
        items = list(criteria.items()) if isinstance(criteria, dict) else [(key, None) for key in criteria]
        shown = items if detailed else items[:3]
        text = ", ".join(brief(key, 60) + (": " + brief(value) if value is not None else "")
                         for key, value in shown)
        return text + (f" (+{len(items) - len(shown)} more)" if len(items) > len(shown) else "")

    for unit in visible_units:
        review = unit.get("last_review") or {}
        evidence = review.get("evidence_ref") or ", ".join(unit["evidence_refs"]) or "none recorded"
        blockers = [*unit["blockers"], *unit["waiting_on"]]
        details = []
        if blockers:
            details.append("blocked by " + ", ".join(blockers))
        if unit["open_children"]:
            details.append("open child units " + ", ".join(unit["open_children"]))
        if return_to := unit.get("return_to"):
            details.append(f"return to {return_to['tier']} {return_to['gate']}")
        if review:
            label = "recorded decision (unverified)" if unit.get("state") == "invalid" else "last review"
            details.append(f"{label} {review['gate']} R{review['iteration']} {review['result']}")
        if previous := unit.get("previous_unit_id"):
            predecessor = unit.get("previous_review")
            verdict = (f"{predecessor['gate']} R{predecessor['iteration']} {predecessor['result']} "
                       f"{predecessor['evidence_ref']}" if predecessor else "acceptance unverified")
            details.append(f"previous unit {previous}: {verdict}")
        if chosen := unit.get("source_learning"):
            details.append(f"selected opportunity {chosen}")
        contract = unit.get("root_contract") or {}
        if contract:
            details.append(f"root contract {brief(contract.get('unit', '?'), 80)} R{contract.get('revision', 0)} "
                           f"({brief(contract.get('source', 'unspecified'), 80)}): "
                           f"{brief(contract.get('intent', 'unspecified'))}")
            if contract.get("acceptance") != unit.get("acceptance"):
                details.append("root acceptance: " + brief(contract.get("acceptance", "unspecified")))
            details.append("root criteria: " + criteria_text(contract.get("criteria") or {}))
            if scope := unit.get("criterion_scope"):
                details.append("local scope: " + criteria_text(scope) + "; local success does not certify root acceptance")
            if revisions := contract.get("revisions"):
                event = revisions[-1]
                revision = f"latest root revision {brief(event.get('id', '?'), 60)} ({brief(event.get('kind', '?'), 40)})"
                if event.get("reason"):
                    revision += ": " + brief(event["reason"])
                details.append(f"{revision} | revision evidence: {brief(event.get('evidence') or 'none recorded')}")
        if intent := unit.get("intent"):
            if (intent.get("basis"), intent.get("source")) != (contract.get("intent"), contract.get("source")):
                details.append(f"request basis ({intent['source']}): {intent['basis']}")
            if intent.get("prior_art"):
                details.append("references: " + ", ".join(intent["prior_art"]))
        for entry in unit.get("learning", []):
            label = "optional next step" if entry["kind"] == "opportunity" else "approach decision"
            item = f"{label} {entry['id']}"
            if entry.get("action"):
                item += f": {entry['action']}"
            if entry.get("observation"):
                item += f" | observed: {entry['observation']} | validate: {entry['validation']}"
            if entry.get("evidence"):
                item += f" | evidence: {entry['evidence']}"
            if entry.get("evidence_issue"):
                item += f" | evidence unverified: {entry['evidence_issue']}"
                item += f" | restore or verify {brief(entry.get('evidence') or 'the learning evidence')} before reuse"
            if check := entry.get("revalidation"):
                item += (f" | revalidation: {brief(check.get('status', 'unknown'), 40)}"
                         f" | criteria: {criteria_text(check.get('criteria') or [])}"
                         f" | candidate: {brief(check.get('candidate') or 'unspecified')}"
                         f" | proof: {brief(check.get('evidence_ref') or 'none recorded')}"
                         f" | reason: {brief(check.get('reason') or 'unspecified')}")
                if detailed and check.get("selected_sha256"):
                    item += f" | selected sha256: {brief(check['selected_sha256'], 64)}"
            details.append(item)
        if (contract or unit.get("state") == "invalid"
                or any(entry.get("revalidation") or entry.get("evidence_issue") for entry in unit.get("learning", []))):
            details.append(f"full status: loop status --unit {unit['flow_unit_id']} --json")
        elif unit.get("learning_count", 0) > len(unit.get("learning", [])):
            details.append(f"material lookup: loop materials --unit {unit['flow_unit_id']} --query <terms>")
        lines.append("%s [%s, round %s] %s — %s" % (
            unit["flow_unit_id"], unit["active_loop_tier"] or unit["runtime_status"], unit["loop_count"],
            _clip(" ".join((unit.get("goal") or unit["title"]).splitlines()), 160), unit["next_action"]))
        lines.append("  acceptance: %s | gate %s: %s | evidence: %s%s" % (
            unit.get("acceptance") or "unspecified", unit["gate_id"], unit["gate_status"],
            evidence, " | " + " | ".join(details) if details else ""))
    if loops.get("message"):
        lines.append(loops["message"])
    for disclosure in loops.get("disclosures") or []:
        if isinstance(disclosure, dict) and disclosure.get("count"):
            lines.append("pruned review pins: %s closed historical receipt(s) disclosed; "
                         "run review-pins --status for details" % disclosure["count"])
    pins = loops.get("review_pins")
    if isinstance(pins, dict):
        pin_line = ("review pins: tree_pins %s present %s protected %s unprotected %s "
                    "missing %s complete: %s" % (
                        pins.get("tree_pins"), pins.get("present"), pins.get("protected"),
                        pins.get("unprotected"), pins.get("missing"),
                        str(bool(pins.get("complete"))).lower()))
        if pins.get("reason"):
            pin_line += " | reason: " + brief(pins["reason"], 160)
        lines.append(pin_line)
    for issue in (loops.get("issues") or [])[:3]:
        lines.append("  evidence issue: " + brief(issue, 240) + " | check the affected unit with loop status --unit <id> --json")
    if len(loops.get("issues") or []) > 3:
        lines.append("Further evidence issues: check the affected unit with loop status --unit <id> --json")
    omitted = loops.get("omitted_units", 0) + len(units) - len(visible_units)
    if omitted:
        lines.append("%s further unit(s): resolve the selected ID with loop status --unit <id> --json" % omitted)
    return lines


def _text_lines(payload, active_rows_limit=bootstrap_compact_index.MAX_TEXT_ROWS):
    resolve = payload.get("resolve") or {}
    project = payload.get("project") or {}
    loops = payload.get("loops") or {}
    tasks = payload.get("tasks") or {}
    risks = payload.get("risks") or {}
    candidates = payload.get("candidates") or {}
    migration = payload.get("migration") or {}
    governance = payload.get("governance") or {}
    lines = [
        "=== Governance Bootstrap (FEAT-033 — schema %s) ==="
        % REPORT_SCHEMA,
        "root: %s | scenario: %s | active=%s plan=%s (%s)"
        % (resolve.get("host_project_root"), resolve.get("scenario_hint"),
           resolve.get("active_version"), migration.get("plan_version"),
           migration.get("status", "unknown")),
        "project: %s | profile=%s trigger=%s permission=%s"
        % (project.get("name"), project.get("profile"), project.get("trigger_mode"),
           project.get("permission_mode")),
    ]
    if project.get(_IN_SCOPE) is not None:
        lines[-1] += " | completed product tasks: in scope %s, out of scope %s" % (
            project[_IN_SCOPE], project[_OUT_OF_SCOPE])
    if payload.get("materials_if_needed"):
        lines.append("materials if needed: " + payload["materials_if_needed"])
    if governance.get("status") == "governance_missing":
        lines.append("governance: governance_missing — %s"
                     % _clip(governance.get("message"), 160))
    active_index = payload.get("active_index")
    if isinstance(active_index, dict):
        lines.extend(bootstrap_compact_index.format_lines(
            active_index, active_rows_limit))
    index = payload.get("index")
    if isinstance(index, dict):
        lines.append(bootstrap_compact_index.format_index_line(index))
    else:
        lines.append("index: deferred (budget_exhausted)")
    lines.extend(format_loop_lines(loops, limit=6))
    # Review R11 N-7: the --format text face discloses the same scope the
    # JSON face carries (the loops-level message is the detailed one,
    # including an empty-closure reason).
    scope_message = loops.get("scope_message") or payload.get("scope_message")
    if scope_message:
        lines.append("scope: %s" % scope_message)
    if tasks:
        lines.append("tasks: total %s completed %s unblocked %s blocked %s "
        "(P0 pending %s)"
        % (tasks.get("total"), tasks.get("completed"),
           tasks.get("unblocked"), tasks.get("blocked"),
           tasks.get("p0_pending")))
    if risks:
        lines.append("risks: open %s (overdue %s, soon %s)"
                     % (risks.get("open"), risks.get("escalation_overdue"), risks.get("escalation_soon")))
    if risks.get("no_deadline") or risks.get("invalid_deadline"):
        lines.append("risk deadlines: none %s, invalid %s"
                     % (risks.get("no_deadline", 0), risks.get("invalid_deadline", 0)))
    if risks.get("unknown_count"):
        disclosed = ", ".join(
            u.get("id", "?") for u in (risks.get("unknown_statuses") or []))
        lines.append(
            "risks-unknown: %s row(s) with status tokens outside the "
            "caliber vocabulary, counted as open (FIX-397④): %s"
            % (risks["unknown_count"], disclosed or "…"))
    items = candidates.get("items") or []
    if items:
        lines.append("candidates: %s"
                     % "; ".join("%s (%s, %s)" % (i["task_id"], i["priority"],
                                                  i["status"])
                                 for i in items))
    elif candidates.get("empty_reason"):
        lines.append("candidates: none — %s (%s)"
                     % (candidates["empty_reason"].get("kind"),
                        candidates["empty_reason"].get("message", "")))
    for note in payload.get("notes") or []:
        lines.append("note: %s" % note)
    lines.append("health: %s — %s"
                 % ((payload.get("health") or {}).get("state"),
                    "run check-governance (v1 not wired)"))
    lines.append(_behavior().format_behavior_line(
        payload.get("behavior")))
    # FEAT-082: the closure metric's text line — one line, right after
    # the behavior line (FEAT-040 convention).
    closure_line = _format_session_closure_line(
        (payload.get("behavior") or {}).get("session_closure"))
    if closure_line:
        lines.append(closure_line)
    next_actions = [action for action in payload.get("next_actions", ()) if action != loops.get("message")]
    if next_actions:
        lines.append("next:")
        for i, action in enumerate(next_actions, 1):
            lines.append("  %d. %s" % (i, action))
    if governance.get("status") == "governance_missing" and governance.get("remedy"):
        if not next_actions:
            lines.append("next:")
        lines.append("  remedy: %s" % _clip(governance.get("remedy"), 200))
    deferred = payload.get("deferred") or []
    lines.append("duration: %sms | budget: %sms | deferred: %d section(s)"
                 % (payload.get("duration_ms"), payload.get("budget_ms"),
                    len(deferred)))
    for entry in deferred:
        lines.append("  deferred: %s (%s)"
                     % (entry["section"], entry["reason"]))
    return lines


def format_text(payload):
    """≤40-line human summary (the --format text face).

    Over the line budget the active_index detail rows shrink first (design
    §2.2); summary lines and disclosures stay.
    """
    limit = bootstrap_compact_index.MAX_TEXT_ROWS
    lines = _text_lines(payload, limit)
    while len(lines) > TEXT_MAX_LINES and limit > 0:
        limit -= 1
        lines = _text_lines(payload, limit)
    if len(lines) > TEXT_MAX_LINES:
        lines = lines[:TEXT_MAX_LINES - 1] + [
            "… text truncated to %d lines; use --format json" % TEXT_MAX_LINES]
    return "\n".join(lines)


# ── CLI (the single I/O-bearing entry; engine wires dispatch only) ──────────


def add_arguments(parser):
    """Register the subcommand's arguments (single source for engine+tests)."""
    parser.add_argument(
        "--budget-ms", type=int, default=DEFAULT_BUDGET_MS,
        help="Wall-clock budget in ms (default %d). On exhaustion the "
             "finished sections are returned and `deferred` names the rest "
             "(fail-safe, never a guessed pass)." % DEFAULT_BUDGET_MS)
    parser.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="Machine-readable JSON aggregate (default) or a ≤40-line "
             "text summary.")
    parser.add_argument(
        "--profile", choices=tuple(PROFILE_CAPS), default="standard",
        help="Projection detail level (v1: caps candidate/recency lists "
             "and drops the overview row on lite).")


def build_arg_parser():
    """Standalone parser mirroring the engine's wiring (tests + direct use)."""
    parser = argparse.ArgumentParser(
        prog="governance-bootstrap",
        description="Read-only bootstrap aggregate (FEAT-033): resolve "
                    "envelope + status projection + deferred health face + "
                    "light candidates in one output.")
    parser.add_argument(
        "--project-root", default=None,
        help="Host project root (default: cwd). Fail-closed when missing.")
    add_arguments(parser)
    return parser


def _scope_release_view(payload, version, host_root):
    """Limit ``loops.units`` to one release's closure (design 6.6).

    Only the internal ``--release-scope`` path reaches here; the daily path
    never calls it, so its payload is byte-identical.
    """
    import release_scope
    payload["loops"] = release_scope.scope_units_view(
        payload.get("loops") or {}, version,
        governance_dir=Path(host_root) / ".governance")
    payload["release_scope"] = version
    payload["scope_message"] = f"scoped to release {version}"
    return payload


def cmd_governance_bootstrap(args):
    """CLI entry wired into verify_workflow.py's dispatch table."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    started = time.monotonic()
    budget_ms = getattr(args, "budget_ms", DEFAULT_BUDGET_MS)
    if not isinstance(budget_ms, int) or budget_ms < 0:
        budget_ms = DEFAULT_BUDGET_MS
    profile = getattr(args, "profile", "standard")

    host_root = getattr(args, "_validated_host_root", None)
    if host_root is None:
        host_root = resolve_entry.resolve_host_root(getattr(args, "project_root", None))
    envelope = resolve_entry.resolve(host_root)

    if not envelope["resolved_root_ok"]:
        # DEC-080 / RISK-038 fail-closed: refuse to present governance state.
        payload = {
            "schema": REPORT_SCHEMA,
            "resolve": envelope,
            "health": _health_face(),
            "next_actions": ["先解决 HOST_PROJECT_ROOT 解析失败（见 diagnostic）"
                             "再重试 governance-bootstrap"],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.exit(1)

    status_fast_path = getattr(args, "_status_fast_path", False)
    report_format = getattr(args, "format", "json")
    payload = _build_payload(
        Path(envelope["host_project_root"]), envelope, budget_ms, profile, started,
        include_session_closure=not status_fast_path, include_wip=status_fast_path,
        include_pending_questions=report_format == "json" and not status_fast_path,
        # 设计 4.4 输出口与 DEC-653：status --json 快速路径保持与 loop status --json 相等，
        # loops.review_pins 只随完整 governance-bootstrap 输出。
        include_review_pins=not status_fast_path,
    )

    # FIX-709 (design 6.6): the internal --release-scope option limits the
    # STATUS view's loops.units to this release's work-unit closure and
    # discloses it.  Every other face is untouched (the daily path passes no
    # option and is byte-identical).  Review R11 N-6: scope BEFORE the 8KB
    # clamp — trimming the unscoped view first would drop units before the
    # closure is built, then report a closure that was never empty.
    release_scope_version = getattr(args, "release_scope", None)
    if release_scope_version:
        _scope_release_view(
            payload, release_scope_version,
            Path(envelope["host_project_root"]))

    payload = _enforce_projection_budget(payload)

    if report_format == "json":
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(format_text(payload))

    if (payload.get("loops") or {}).get("state") == "invalid":
        sys.exit(2)
