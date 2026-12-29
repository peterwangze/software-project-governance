#!/usr/bin/env python3
"""Change-control triage engine + machine record writer — FIX-237.4 / ADR-017 §4.4.

FEAT-013 / RISK-046 adds the dispatch-lock write API
(:func:`acquire_dispatch_locks` + :func:`agent_locks_acquire_cli`): the
Coordinator's ``agent-locks.json`` acquisition is machine-validated at
write time — pre-write path existence (a lock may not target a
nonexistent file unless declared ``expected_new``), and a same-day
change-triage ``files`` cross-check (mismatch = disclosed WARN, never
blocking). Hand-assembling dispatch locks is the RISK-046 drift root
cause; the write API is the root-cause fix.

The ``change-triage`` CLI (verify_workflow.py thin entry) delegates here. A
new **product-code** task MUST complete the mandatory five-step triage before
it is created in plan-tracker:

  a. **dependency analysis** — runs task-priority-analysis
     (:mod:`task_priority` parse + compute) and snapshots the full tool
     output (rendered text + JSON report) into the triage record;
  b. **priority determination** — P0/P1/P2/P3 with in-flight task counts and
     the version-chain context from the plan-tracker roadmap;
  c. **conflict check** — same-file overlap with in-flight tasks (the
     existing triage records are the machine registry of in-flight file
     sets; completed tasks never conflict);
  d. **version adaptation** — target version validated against the project's
     current version (the plan-tracker roadmap's highest released row;
     FIX-288 two-layer semantics — never the workflow/plugin version) and
     the planned-next version in the roadmap;
  e. **execution side-effect declaration** (FIX-271 / AUDIT-146 §7.2 R2) —
     any outside-repo side effect implied by the task's ``files`` /
     rationale / acceptance (installer execution, real profile writes,
     network publishing) MUST be declared (``declared_side_effects``:
     side-effect surface + blast radius); a user-real-environment touch
     auto-attaches the R1 (one-of-three) review condition; an undeclared
     detectable side effect records a WARN issue (advisory — never
     silent, never blocking). The step lands in the record as the purely
     additive ``analysis.side_effect`` field.

Behavior contract (ADR-017 §4.4 / FIX-237.4 / DEC-139):

  - **Fail-closed intake**: an unknown task-family dependency, a priority
    outside P0/P1/P2/P3, an empty ``files`` list, a target version lower than
    the current version, a new-task dependency cycle, or a malformed task id
    produces NO record and a non-zero CLI exit — the task cannot be created
    without a triage record. Step-e WARN issues are advisory (exit 0) —
    the WARN lives in the CLI output and the machine record.
  - **Prior-art intake gate (FEAT-111 / DEC-377④)**: a design/research
    family task (``PRIOR_ART_REQUIRED_FAMILIES`` — FEAT/DESIGN/
    RESEARCH/AUDIT, derived from the repo's task-family vocabulary) MUST
    carry a prior-art external-input face (``prior_art`` entries citing
    precedent/competitor/external evidence); missing or placeholder
    entries → ``{"error": ...}`` zero-write, exactly like the other
    fail-closed intake conditions. Execution/repair families are exempt
    with the additive disclosure key ``prior_art_required=false``.
    ``PRIOR_ART_NORMALIZATION_DATE`` bounds the Check-32 record-validity
    face (historical records are exempt — they are immutable and cannot
    retroactively gain a prior-art face).
  - **Machine record**: ``.governance/change-triage/{TASK_ID}.json`` holds
    the five-step analysis + the ``task-priority-analysis`` snapshot
    (``report_json`` + ``report_text``); an evidence-log row (id
    ``TRIAGE-{TASK_ID}``) is appended at the same time. The evidence-log
    call snapshot contract = the JSON command output stored in the record
    (FIX-237.5).
  - **Schema stability (FIX-271)**: ``TRIAGE_SCHEMA_VERSION`` stays 1 —
    step e is a purely additive optional field (``analysis.side_effect``)
    appended after the four existing step keys; no reader (Check 32
    validates the four required steps only) rejects unknown analysis
    fields, so existing records and consumers stay byte/shape compatible.
  - **Single record per task (FIX-247)**: re-triaging an already-recorded
    task id is rejected (fail-closed) — the machine record is immutable and
    a duplicate would self-conflict plus double the evidence row.
  - **Best-effort all-or-nothing (FIX-247)**: the record and its evidence
    row are written record-first, then evidence row. If the evidence append
    fails after the record write, the record is rolled back so no
    half-written triage remains; true cross-file atomicity is not achievable
    without a journal, so a rollback that itself fails leaves the record
    behind (residual risk, reported via the returned ``error``).
  - **Quick lane boundary (FIX-228)**: only ``.governance/`` governance
    record changes may skip triage; any new task touching product code
    (skills/**, agents/**, infra/**, commands/**, ...) MUST run the standard
    path. Check 32 (checks.triage_domain) enforces the record requirement.
  - **Cycle tolerance (FIX-237.2/237.3)**: existing graph cycles are WARN
    (snapshotted, never blocking). A cycle CREATED BY the new task itself is
    fail-closed.
  - **Purity contract**: analysis helpers perform no file I/O and no
    side effects; all I/O lives in :func:`run_triage` /
    :func:`load_triage_records` / :func:`acquire_dispatch_locks` /
    :func:`agent_locks_acquire_cli` (FEAT-013 dispatch-lock writer — the
    same machine-write discipline as the triage record). The module
    imports only the standard library, :mod:`task_priority` (peer, pure)
    and the CLI-only envelope helper :mod:`cli_diagnostics`;
    :mod:`governance_store` (the lock family's target lock and atomic
    writer) is imported inside the functions that touch the store.

Usage::

    from change_triage import run_triage
    text = Path(".governance/plan-tracker.md").read_text(encoding="utf-8")
    summary = run_triage(
        task_id="FIX-241", title="...", priority="P2",
        target_version="0.73.0", depends_on=["FIX-237"],
        files=["skills/software-project-governance/infra/x.py"],
        reason="...", plan_tracker_text=text,
        current_version="0.72.0", governance_dir=Path(".governance"),
    )
    if summary.get("error"):
        sys.exit(2)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

from cli_diagnostics import (COMMAND_REMEDIES, Refusal, refused, refused_exc,
                             with_command_remedy)
import task_priority
from task_priority import (
    demand_source_distribution,
    format_report,
    parse_task_dependencies,
    task_row_is_completed,
)


__version__ = "0.77.0"

# Record layout (relative to .governance/).
TRIAGE_SUBDIR = "change-triage"
TRIAGE_SCHEMA_VERSION = 1
TRIAGE_WITHDRAWAL_SUFFIX = ".withdrawals.jsonl"
TRIAGE_WITHDRAWN_MATERIAL_SUBDIR = "withdrawn-triage"
PRIORITIES = ("P0", "P1", "P2", "P3")
UNVERSIONED_MARKERS = ("未规划版本", "未定版本", "—", "-", "")

# FEAT-077 / ADR-021 §2.2.1 — demand_source (M1 provenance) 三值封闭枚举 +
# 中文标注词汇（§2 术语与字段命名先决裁决；evidence 行〔标注〕用）。CLI
# --demand-source 旗标已随 FEAT-080 (B3) required=True 接线——写路径窗口
# 关闭（DEC-290(5)）。
DEMAND_SOURCES = ("user-named", "active-defect", "machine-signal")
DEMAND_SOURCE_ZH = {
    "user-named": "用户点名",
    "active-defect": "活性缺陷",
    "machine-signal": "机器信号",
}

# FEAT-013 / RISK-046 — dispatch-lock write API constants.
LOCK_FILE_NAME = "agent-locks.json"
DEFAULT_LOCK_TTL_SECONDS = 14400  # 4h — matches the live M7.6a practice

_TASK_ID_RE = re.compile(r"^[A-Z]+-\d+$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

# Task-family prefixes — REL-108 CR0-10: this mirror now serves the MIRROR
# GUARD only (tests/test_rel108_s8_identity.py pins it equal to
# task_priority._TASK_FAMILY_PREFIXES and to archive_parsing's table minus DOC). Task
# identity at runtime goes through ``task_priority.is_task_reference``
# (K2 rule one); the classification below reads task_priority's copy. The
# cross-entity mirror below is in the same position (CR1-05): the
# classifier (``classify_dep_refs``) reads task_priority's two tables,
# this copy only feeds the guard.
_TASK_FAMILY_PREFIXES = frozenset({
    "FIX", "REL", "AUDIT", "REQ", "FMT", "DIAG", "MAINT", "SYSGAP", "TD",
    "DESIGN", "VAL", "CLEANUP", "PRINCIPLE", "TASK", "RESEARCH", "ACCEPT",
    "INIT", "PLAN", "FEAT", "DOC",
})
_CROSS_ENTITY_PREFIXES = frozenset({
    "RISK", "DEC", "REVIEW", "EVD", "TIER", "CONSTRAINT", "TOOL", "ADR",
})

# FEAT-111 / DEC-377④ — prior-art intake gate（设计/研究类任务外部输入面）。
#
# 分类表从仓库权威任务族词汇派生（上方 ``_TASK_FAMILY_PREFIXES``，与
# task_priority/archive 同源——语义子集，不发明新前缀；ratchet 测试钉死
# 子集关系）：设计/研究类 = 新能力设计（FEAT——本票自身即设计类任务）、
# 显式设计（DESIGN）、调研（RESEARCH）、审计/调研（AUDIT，如 AUDIT-160
# 三路调研）。执行/修复类（FIX/REL/MAINT/FMT/DIAG/...）豁免——外部先例
# 同样支持该边界：Rust RFC Prior art 节/专利审查 prior-art 检索/学术新颖性
# 审查/CERN 变更控制分型均只对设计/提案类工作强制先例面，不对缺陷修复与
# 发布执行类强制。先例出处：AUDIT-160 路线 C 外部杠杆审计（「工程效能系统
# 活动分型」先例）→ DEC-377④ 用户裁决采纳。
PRIOR_ART_REQUIRED_FAMILIES = frozenset({
    "FEAT", "DESIGN", "RESEARCH", "AUDIT",
})

# Check 32 记录校验的 normalization 边界：created_at >= 本日期的设计/研究类
# 记录 MUST 携带合法 prior_art 面；此前记录（含无 created_at 的历史/夹具
# 形态）豁免——不可变记录无法追溯补先例（TRIAGE_NORMALIZATION_DATE 同款
# 日期边界先例）。钉在门禁生效日 2026-10-29：本票自身（FEAT-111）的
# triage 记录于 2026-10-28（门禁实现落地前）入账，属边界前历史形态；
# CLI fail-closed 门禁自代码落地即生效（无日期边界），仅记录校验面以
# 本日期为界。
PRIOR_ART_NORMALIZATION_DATE = date(2026, 10, 29)

# 占位串判定——词汇镜像 verify_workflow 的 PRODUCT_SUCCESS_PLACEHOLDER_RE
# 语义族（todo/tbd/to_be_defined/n\/a/none/null/unknown + 待补/待定/暂无/
# 占位），FULL-match 于 strip 后的整条目：诚实引用 merely CONTAINING 该族
# 词（如「无直接 unknown 先例」）不拒——锚定整条目，非子串搜索。
_PRIOR_ART_PLACEHOLDER_RE = re.compile(
    r"(?:todo|tbd|to[\s_-]*be[\s_-]*defined|n[\s/-]*a|none|null|unknown|"
    r"待补|待定|暂无|占位)",
    re.IGNORECASE)


def is_prior_art_placeholder(entry: str) -> bool:
    """True when one prior-art entry is an empty/placeholder no-op.

    Single source for both faces（FIX-292 无第二语义教训）: the run_triage
    intake rejection and the Check 32 record-validity judgement consume
    THIS predicate — no second definition elsewhere.
    """
    text = str(entry or "").strip()
    if not text:
        return True
    return bool(_PRIOR_ART_PLACEHOLDER_RE.fullmatch(text))


def normalize_prior_art_entries(entries) -> list:
    """Strip + drop empty entries (order preserved); no other filtering —
    placeholder judgement is the required-family rejection's concern."""
    return [str(e).strip() for e in (entries or []) if str(e).strip()]


def split_cli_items(raw) -> list:
    """Read comma/semicolon lists from one or more CLI option values in order."""
    groups = [raw] if isinstance(raw, str) else (raw or [])
    return [item.strip() for group in groups for item in re.split(r"[,;]", group)
            if item.strip()]


def _recorded_entry_hints(record):
    """Index only per-entry explanations the original intake actually recorded."""
    analysis = record.get("analysis")
    dependency = analysis.get("dependency") if isinstance(analysis, dict) else None
    hints = dependency.get("dependency_entry_hints") if isinstance(dependency, dict) else None
    if not isinstance(hints, list):
        return {}
    return {hint["entry"]: hint for hint in hints if isinstance(hint, dict)
            and isinstance(hint.get("entry"), str) and isinstance(hint.get("detail"), str)
            and isinstance(hint.get("matched_ids"), list)
            and all(isinstance(ref, str) for ref in hint["matched_ids"])}


def classify_dep_refs(raw, known_task_ids=frozenset(), live_task_ids=None, *, unit_ids=(), native_task_ids=(),
                      previous_intake=None) -> dict:
    """Classify each entry, keeping exact unit IDs before reading task tokens.

    The existing prefix and cross-entity hints still describe task tokens.
    The same ID can be a unit in one entry and a cross-entity hint in
    another. ID lists are deduplicated only after that classification.
    Entry hints account for unrecognized text and partial token matches.
    """
    live = frozenset(live_task_ids) if live_task_ids is not None else frozenset(known_task_ids)
    known_units = frozenset(unit_ids)
    native_tasks = frozenset(native_task_ids)
    old_hints = _recorded_entry_hints(previous_intake) if previous_intake else {}
    registered = previous_intake.get("depends_on", []) if old_hints else ()
    items = [str(item) for item in raw] if isinstance(raw, (list, tuple)) else str(raw or "")
    deps, exact_units, unregistered, cross_entity, entry_hints = [], [], [], [], []
    for entry in split_cli_items(items):
        previous_hint = old_hints.get(entry)
        tokens = list(task_priority.iter_reference_tokens(entry, simple_only=True))
        whole_entry = bool(tokens and tokens[0][0] == entry)
        exact = entry in known_units and previous_hint is None
        if previous_hint is not None:
            # Match the original lexical tokens, never a later alias of the whole entry.
            # matched_ids also contains non-task references, so it alone cannot establish an edge.
            entry_hints.append(previous_hint)
            tokens = [token for token in tokens if token[0] in previous_hint["matched_ids"]
                      and isinstance(registered, list) and token[0] in registered]
        elif exact:
            exact_units.append(entry)
            deps.append(entry)
            # A numbered unit still carries its established prefix hint.
            if not whole_entry:
                tokens.clear()
        elif entry in native_tasks:
            deps.append(entry)
            if not whole_entry:
                tokens.clear()
        elif not whole_entry:
            entry_hints.append({
                "entry": entry,
                "matched_ids": list(dict.fromkeys(token[0] for token in tokens)),
                "detail": ("只按取出的编号处理，其余部分未读取。"
                           if tokens else "未匹配现有流程单元或编号，未登记为依赖。"),
            })
        for token in tokens:
            task_id = token[0]
            prefix = token["prefix"]
            if task_priority.is_task_reference(task_id, known_task_ids):
                deps.append(task_id)
                if (task_id in live
                        and prefix not in task_priority._TASK_FAMILY_PREFIXES
                        and prefix not in task_priority._CROSS_ENTITY_PREFIXES):
                    unregistered.append(task_id)
            elif prefix in task_priority._CROSS_ENTITY_PREFIXES:
                if not exact:
                    cross_entity.append(task_id)
            else:
                unregistered.append(task_id)
    return {
        "deps": list(dict.fromkeys(deps)),
        "exact_units": list(dict.fromkeys(exact_units)),
        "unregistered_prefix_deps": list(dict.fromkeys(unregistered)),
        "cross_entity_refs": list(dict.fromkeys(cross_entity)),
        "dependency_entry_hints": entry_hints,
    }


def split_dep_ids(raw, known_task_ids=frozenset()) -> list:
    """Thin wrapper over :func:`classify_dep_refs` — the kept deps only.

    Kept for the historical call sites; the classification itself lives in
    one place (REL-108 CR0-02).
    """
    return list(classify_dep_refs(raw, known_task_ids)["deps"])


def _report_to_json(report) -> dict:
    """Serialize a task_priority.PriorityReport to a JSON-safe dict.

    FEAT-077 / ADR-021 §2.2.2: the snapshot carries the provenance
    distribution (+1 additive key) so the triage record's dependency
    analysis snapshot self-describes its demand-source mix.
    """
    return {
        "total": report.total,
        "completed": [t.task_id for t in report.completed],
        "blocked": [
            {"task_id": b.task.task_id,
             "blocking_dependencies": list(b.blocking_dependencies)}
            for b in report.blocked
        ],
        "unblocked": [t.task_id for t in report.unblocked],
        "recommended_next": [t.task_id for t in report.recommended_next],
        "non_executable": [t.task_id for t in report.non_executable],
        "cycles": [list(c) for c in report.cycles],
        "cycle_warning": report.cycle_warning,
        "demand_source_distribution": demand_source_distribution(report),
        "no_dependency_source": report.no_dependency_source,
        "dependency_warnings": list(report.dependency_warnings),
    }


def _would_create_cycle(task_id: str, depends_on: list, report, *,
                        intake_unit_id=None, exact_units=(), flow_units=()) -> bool:
    """True when adding ``task_id -> depends_on`` edges closes a cycle.

    The new task is not in the table yet, so a cycle can only form when
    ``task_id`` already exists as a table row (re-triage) and one of its new
    dependencies transitively depends back on it. Existing graph cycles are
    NOT counted here — they are WARN-level (FIX-237.3 tolerance).
    """
    graph = dict(report.dependency_graph or {})
    if task_id not in graph:
        return False
    # A validated native declaration may order two units of the same task.
    # A completed sibling satisfies that unit edge without a task self-edge.
    completed_siblings = set()
    if intake_unit_id and exact_units:
        observed = {}
        for unit in flow_units:
            unit_id = unit.get("flow_unit_id") if isinstance(unit, dict) else None
            if unit_id in exact_units and unit_id not in (intake_unit_id, task_id):
                # Duplicate IDs cannot establish a unique owner's completed unit.
                observed[unit_id] = None if unit_id in observed else unit
        completed_siblings = {
            unit_id for unit_id, unit in observed.items()
            if unit is not None and unit.get("task_id") == task_id
            and unit.get("runtime_status") == "completed"
        }
    targets = tuple(report.dependency_aliases.get(dep, dep) for dep in depends_on
                    if dep not in completed_siblings)
    graph[task_id] = targets

    def _reaches(start: str, target: str, seen) -> bool:
        if start == target:
            return True
        if start in seen:
            return False
        seen.add(start)
        return any(_reaches(dep, target, seen) for dep in graph.get(start, ()))

    return any(_reaches(dep, task_id, set()) for dep in targets)


def _live_completion_rows(plan_tracker_text: str) -> dict:
    """``{task_id: (completed, status_cell)}`` for the live task-table rows.

    The completion predicate is the ONE row predicate both faces use
    (:func:`task_priority.task_row_is_completed`, REL-108 S25 / AD-2) — never
    a second handwritten ``is_completed() or … == "已完成"``.
    """
    rows = {}
    for task in task_priority.parse_task_dependencies(plan_tracker_text):
        rows[task.task_id] = (
            task_row_is_completed(task.status),
            task.status,
        )
    return rows


def _archive_completion(governance_dir, *, plan_path=None, archive_read_errors=None):
    """Read sources independently; a failed reader contributes no completion facts."""
    from governance_archive_data import load_completed_task_index, load_completed_task_rows

    index_ids = load_completed_task_index(governance_dir, archive_read_errors=archive_read_errors)
    source_ids = load_completed_task_rows(governance_dir, plan_path=plan_path,
                                         archive_read_errors=archive_read_errors)
    return index_ids, frozenset(index_ids | source_ids)


def _archive_completed_ids(governance_dir, *, plan_path=None) -> frozenset:
    """Return the completion union, including the data source's eligible hot rows."""
    return _archive_completion(governance_dir, plan_path=plan_path)[1]


def _intake_archive(governance_dir, plan_path):
    """Share one lazy archive sample and its diagnostics within an evaluation."""
    errors = []
    sample = None

    def read():
        nonlocal sample
        if sample is None:
            sample = _archive_completion(governance_dir, plan_path=plan_path,
                                         archive_read_errors=errors)
        return sample

    return read, errors


def _with_archive_read_errors(result, errors):
    if not errors:
        return result
    if result.get("error"):
        return {**result, "details": {**result.get("details", {}), "archive_read_errors": errors}}
    return {**result, "archive_read_errors": errors}

def completed_task_ids(plan_tracker_text: str, governance_dir,
                       flow_units=None, *, plan_path=None, archive_completed_ids=None) -> frozenset:
    """REL-108 §K2 rule two — ONE completion predicate for every consumer.

    A task is completed when ANY of these three branches holds:

      (a) its live task row passes the completion predicate (``is_completed``
          — ✅, or the FIX-393 anchored ``committed`` form — or the status
          cell is exactly 「已完成」);
      (b) it has flow units and ALL of them are ``completed`` (zero units
          does not count). Units are mapped to the task through the unit's
          ``task_id`` — a unit id is never used as a task id;
      (c) an archive reader proves it completed AND the live table has no
          row for it that fails the completion predicate — a row reading
          in-progress / blocked / paused / unreadable keeps the task in
          flight; the archive claim does not override an unfinished row
          (FIX-341's orientation; the old union form is retired — see S8c).

    NOT a union: branch (c) is ruled out by an unfinished live row. The
    dependency face and the conflict face both consume THIS result, and
    :func:`status_contradictions` names the (c)-blocked cases so each face
    can say 「状态矛盾」.

    A task with several units where only some are closed is NOT completed
    (the conflict check excludes by whole task, not by unit).

    Args:
        plan_tracker_text: raw plan-tracker markdown.
        plan_path: optional physical hot plan for the archive reader to consult.
        governance_dir: ``.governance`` root for the two archive readers.
        flow_units: optional iterable of unit dicts (``task_id`` +
            ``runtime_status``); omit it when the caller has no unit state.

    Returns:
        frozenset of completed task IDs (never raises; unreadable archives
        degrade to an empty contribution).
    """
    live = _live_completion_rows(plan_tracker_text)
    done = {task_id for task_id, (completed, _status) in live.items()
            if completed}
    done.update(units_completed_task_ids(flow_units))
    if archive_completed_ids is None:
        archive_completed_ids = _archive_completed_ids(governance_dir, plan_path=plan_path)
    for task_id in archive_completed_ids:
        if task_id in live and not live[task_id][0]:
            continue  # (c) needs "no unfinished live row"
        done.add(task_id)
    return frozenset(done)


def status_contradictions(plan_tracker_text: str, governance_dir, *,
                          plan_path=None, archive_completed_ids=None) -> frozenset:
    """Tasks whose live row is unfinished while an archive reader says done.

    These stay in flight (unless every unit is closed) and both output faces
    carry one 「状态矛盾」 sentence for them (design S8c case 10/11).
    """
    live = _live_completion_rows(plan_tracker_text)
    if archive_completed_ids is None:
        archive_completed_ids = _archive_completed_ids(governance_dir, plan_path=plan_path)
    return frozenset(task_id for task_id in archive_completed_ids if task_id in live and not live[task_id][0])


def units_completed_task_ids(flow_units) -> frozenset:
    """The flow-unit face of §K2 rule two: tasks whose units are ALL closed.

    Exposed separately because the dependency face needs it apart from the
    archive claim: a hot in-progress row outranks a STALE archive claim
    (FIX-341 layering, kept), but an all-units-closed task outranks the row
    (E31 — the row write-back was simply missed).
    """
    by_task: dict = {}
    for unit in flow_units or ():
        if not isinstance(unit, dict):
            continue
        task_id = str(unit.get("task_id") or "").strip()
        if not task_id:
            continue
        by_task.setdefault(task_id, []).append(
            str(unit.get("runtime_status") or ""))
    return frozenset(
        task_id for task_id, states in by_task.items()
        if states and all(state == "completed" for state in states))


def _in_flight_notes(plan_tracker_text: str, contradicted_ids) -> dict:
    """``{task_id: {"reason"[, "remedy"]}}`` — why a conflict entry is in flight.

    Two classes share the ONE reason column (design S8c/S8d):
      - hand-written ``committed`` with no ops anchor (FIX-393: still in
        flight) — carries the anchor remedy;
      - 「状态矛盾」: the live row is unfinished while an archive reader says
        completed (and not every unit is closed, or the task would be done).
        Both texts join into the same reason rather than overwriting.
    """
    notes = {}
    for task in task_priority.parse_task_dependencies(plan_tracker_text):
        reasons = []
        remedy = None
        if task_priority.status_is_unanchored_committed(task.status):
            reasons.append("任务行显示 committed，但没有操作锚；按 FIX-393 该行"
                           "不算已收口，仍算在途")
            remedy = ("确认已完成时用 `task-row-update --anchor` 补一次"
                      "操作锚；或等该任务的全部流程单元完成")
        if task.task_id in contradicted_ids:
            reasons.append("状态矛盾：任务表行未完成而归档记为完成")
        if reasons:
            entry = {"reason": "；".join(reasons)}
            if remedy:
                entry["remedy"] = remedy
            notes[task.task_id] = entry
    return notes


def run_dependency_analysis(plan_tracker_text: str, depends_on: list,
                            task_id: str = "",
                            archive_completed_ids=None,
                            proven_completed_ids=None,
                            unit_completed_ids=None,
                            unit_status=None,
                            contradicted_ids=None,
                            unregistered_prefix_deps=None,
                            cross_entity_refs=None, *, exact_units=(), report_tasks=None,
                            records=(), flow_units=(), source_warnings=(), intake_unit_id=None, dependency_bindings=()) -> dict:
    """Step a — run task-priority-analysis and snapshot its full output.

    Args:
        plan_tracker_text: raw plan-tracker markdown (passed as text so the
            compute path stays I/O-free).
        depends_on: the KEPT task dependency IDs (from
            :func:`classify_dep_refs`).
        task_id: the new task id (used only for new-task cycle detection).
        archive_completed_ids: optional set of task IDs proven completed by
            ``.governance/archive/index.md`` (FIX-341 — the caller loads it
            via :func:`task_priority.read_archive_index_completed_ids`; this
            function stays pure). A dep with NO hot-table row that appears in
            the set is resolved instead of fail-closed unknown. Omitting it
            keeps the pre-FIX-341 behavior exactly.
        proven_completed_ids: REL-108 §K2 rule two — the completion predicate
            from :func:`completed_task_ids` (three branches). Injected, not
            computed here, so this function keeps its purity.
        unit_completed_ids: the unit-only face of the same predicate
            (:func:`units_completed_task_ids`). Precedence, documented once:
            a hot unfinished row still outranks a stale ARCHIVE claim
            (FIX-341's orientation, kept), while an all-units-closed task
            outranks the row (E31).
        unit_status: ``{unit_id: runtime_status}`` for deps that ARE unit ids
            (the ``--depends-on`` unit face). An existing unit id resolves by
            its own status — completed satisfies, anything else blocks —
            exactly the pre-S8c behavior for those deps.
        exact_units: direct declarations which exactly match an existing unit;
            the unit's own status takes precedence over an equally named task.
        intake_unit_id: source unit whose declaration passed native preview.
        contradicted_ids: tasks whose live row is unfinished while an archive
            reader says completed. A dep of that class is blocked AND gets
            one 「状态矛盾」 sentence in ``status_contradictions``.
        unregistered_prefix_deps / cross_entity_refs: the two hint faces from
            :func:`classify_dep_refs`, passed through to the output/record —
            hints never change the intake result.
        report_tasks / records / flow_units / source_warnings: the project
            inputs observed before this intake. They feed the global report;
            checks of the new declaration use their own completion facts.

    Returns:
        dict with ``unblocked`` / ``blocked`` / ``blocked_by`` /
        ``unknown_deps`` / ``archive_resolved_deps`` /
        ``unregistered_prefix_deps`` / ``cross_entity_refs`` /
        ``status_contradictions`` / ``cycles`` / ``cycle_warning`` /
        ``new_task_cycle`` and the ``snapshot`` (``tool``,
        ``module_version``, ``report_json``, ``report_text``). Never raises.
    """
    tasks = parse_task_dependencies(plan_tracker_text) if report_tasks is None else report_tasks
    report = task_priority.compute_registered_task_report(
        tasks, records, flow_units, archive_completed_ids=archive_completed_ids,
        source_warnings=source_warnings)
    status_map = {t.task_id: t for t in tasks}
    # FIX-341: second resolution layer — hot table first, then the injected
    # archive-completed set, then fail-closed (FIX-171 conservative default).
    archive_done = frozenset(archive_completed_ids or ())
    proven_done = frozenset(proven_completed_ids or ())
    # No-row deps may resolve through the archive-only face (FIX-341) or the
    # unified predicate; deps WITH a row must clear the predicate itself —
    # the archive claim alone never satisfies an unfinished live row.
    no_row_done = archive_done | proven_done
    unit_done = frozenset(unit_completed_ids or ())
    units = dict(unit_status or {})
    exact_unit_ids = frozenset(exact_units)
    contradicted = frozenset(contradicted_ids or ())

    bound = {item["reference"]: item["unit_ids"] for item in dependency_bindings}
    unknown_deps = []
    blocked_by = []
    archive_resolved = []
    contradictions = []
    for dep in depends_on:
        task = status_map.get(dep)
        if dep in bound:
            is_blocked = any(units.get(uid) != "completed" for uid in bound[dep])
        elif dep in units and (dep in exact_unit_ids or task is None):
            is_blocked = units[dep] != "completed"
        elif task is None:
            if dep in no_row_done:
                archive_resolved.append(dep)  # archived/in-unit proved done
            else:
                unknown_deps.append(dep)  # fail-closed (FIX-171 conservative)
            continue
        else:
            # The shared task completion predicate still applies to extracted
            # task references and callers without an exact-unit declaration.
            is_blocked = dep not in proven_done and not task_row_is_completed(task.status)
        if is_blocked:
            blocked_by.append(dep)
            if task is not None and dep in contradicted:
                contradictions.append(
                    "依赖 {0}：状态矛盾：任务表行未完成而归档记为完成".format(dep))

    report_json = _report_to_json(report)
    return {
        "unblocked": [t.task_id for t in report.unblocked],
        "blocked": [b.task.task_id for b in report.blocked],
        "blocked_by": blocked_by,
        "unknown_deps": unknown_deps,
        "archive_resolved_deps": archive_resolved,
        "unregistered_prefix_deps": list(unregistered_prefix_deps or ()),
        "cross_entity_refs": list(cross_entity_refs or ()),
        "status_contradictions": contradictions,
        "cycles": [list(c) for c in report.cycles],
        "cycle_warning": report.cycle_warning,
        "new_task_cycle": bool(task_id) and _would_create_cycle(
            task_id, depends_on, report, intake_unit_id=intake_unit_id,
            exact_units=exact_unit_ids, flow_units=flow_units),
        "snapshot": {
            "tool": "task-priority-analysis",
            "module_version": getattr(task_priority, "__version__", "unknown"),
            "report_json": report_json,
            "report_text": format_report(report),
        },
    }


def parse_version_chain(plan_tracker_text: str) -> list:
    """Parse the ``版本路线图`` roadmap table into a version chain.

    Header-driven: the ``版本`` and ``状态`` columns are located by header
    cell text. Markdown emphasis (``**0.73.0**``) is stripped. Parsing stops
    at the first row whose version cell does not match a version shape
    (``\\d+\\.\\d+`` — FIX-250 P3-1 / FIX-248 R0), so trailing tables after the
    roadmap are never appended.

    Raises:
        ValueError: ``version_chain.unrecognized_header`` — a header whose
            first cell merely CONTAINS 「版本」 (e.g. ``版本/里程碑``) but
            whose row carries no exact 「版本」 column (FIX-480 fail-closed:
            the pre-fix code crashed the data-row lookup with a bare
            ``KeyError``; the structured error names the offending header so
            the tracker can be fixed, and is never swallowed into an empty
            chain).

    Returns:
        list of dicts ``{"version": str, "status": str}`` in row order.
    """
    rows = []
    header_idx = {}
    for line in str(plan_tracker_text or "").splitlines():
        line = line.strip()
        if not line.startswith("|") or "---" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if "版本" in cells[0] and "状态" in cells:
            header_idx = {
                name: i for i, name in enumerate(cells)
                if name in ("版本", "状态")
            }
            if "版本" not in header_idx:
                raise ValueError(
                    "version_chain.unrecognized_header: roadmap header "
                    "first cell {0!r} contains 「版本」 but the row has no "
                    "exact 「版本」 column (cells: {1!r}) — the version "
                    "chain cannot be located fail-closed; rename the "
                    "column to exactly 「版本」".format(cells[0], cells))
            continue
        if not header_idx or len(cells) <= max(header_idx.values()):
            continue
        version = re.sub(r"[*`]", "", cells[header_idx["版本"]]).strip()
        status = re.sub(r"[*`]", "", cells[header_idx["状态"]]).strip()
        if version:
            if not re.match(r"\d+\.\d+", version):
                break
            rows.append({"version": version, "status": status})
    return rows


def analyze_priority_context(plan_tracker_text: str, priority: str) -> dict:
    """Step b — priority determination context (in-flight + version chain).

    Args:
        plan_tracker_text: raw plan-tracker markdown.
        priority: proposed priority, MUST be P0/P1/P2/P3.

    Returns:
        dict with ``proposed``, ``in_flight`` (per-priority counts of
        non-completed tasks) and ``version_chain``.

    Raises:
        ValueError: priority outside P0/P1/P2/P3.
    """
    priority = str(priority or "").strip().upper()
    if priority not in PRIORITIES:
        raise ValueError(
            "priority must be one of {0} (got {1!r})".format("/".join(PRIORITIES), priority))
    tasks = parse_task_dependencies(plan_tracker_text)
    in_flight = dict.fromkeys(PRIORITIES, 0)
    for task in tasks:
        if not task.is_completed() and task.priority in in_flight:
            in_flight[task.priority] += 1
    return {
        "proposed": priority,
        "in_flight": in_flight,
        "version_chain": parse_version_chain(plan_tracker_text),
    }


def _version_tuple(version: str):
    """``(major, minor, patch)`` for a semver string, else None."""
    if not _SEMVER_RE.match(str(version or "")):
        return None
    return tuple(int(part) for part in version.split("."))


# Release/planned roadmap status tokens (FIX-288 ⑨). A roadmap row counts as
# RELEASED when its status cell contains 「已发布」 (live variants: 已发布 /
# 已发布（tag 缺失待修）/ 已发布——origin/master=...; NOT 已撤回/失效 nor 发布事故 /
# 不可信发布). Planned-next candidates keep the FIX-237.4 keyword set.
_RELEASED_STATUS_TOKEN = "已发布"
_PLANNED_STATUS_KEYWORDS = ("规划", "未发布", "进行中")


def derive_project_current_version(plan_tracker_text: str) -> str:
    """Step-d fact source (FIX-288 ⑨): the PROJECT's current version.

    Two-layer version semantics: the WORKFLOW version (the plugin's own
    SKILL.md frontmatter) is NOT the project's current version. A host
    project may be arbitrarily older — or have no version roadmap at all —
    and validating its new tasks against the workflow version
    fail-closed-rejected legal target versions (router REL-002 live
    recurrence after EVO-004/EV-038). The project current version is the
    HIGHEST 「已发布」 row of the host plan-tracker version roadmap.

    Pure: parses the passed text, performs no I/O.

    Returns:
        The highest released semver row (e.g. ``"0.78.0"``), or ``""`` when
        the roadmap has no released row (or no roadmap) —
        :func:`validate_version` then skips the lower-bound comparison, so a
        no-version-planning host can triage normally.
    """
    released = []
    for row in parse_version_chain(plan_tracker_text):
        if _RELEASED_STATUS_TOKEN in str(row.get("status", "")):
            vt = _version_tuple(row.get("version", ""))
            if vt is not None:
                released.append((vt, str(row["version"])))
    if not released:
        return ""
    return max(released, key=lambda item: item[0])[1]


def _planned_next_version(version_chain: list, current_version: str):
    """Planned-next roadmap version for step d (FIX-288 ⑨ selection fix).

    The pre-fix selector returned the FIRST row (in roadmap row order) whose
    status contained a planned keyword — on the live roadmap the stale
    「0.66.2 补偿发布规划中」 row precedes the released 0.73.0-0.78.0 block, so
    every triage recorded ``planned_next="0.66.2"`` and emitted a false
    mismatch WARN. Correct selection: among planned-keyword rows, the LOWEST
    version STRICTLY ABOVE the project current version; when the current
    version is unknown, the lowest planned version overall; when every
    planned row sits at-or-below the current version, ``None`` (no advisory
    WARN — there is no next planned version to mismatch).

    Args:
        version_chain: roadmap rows (``{"version", "status"}``) from
            :func:`parse_version_chain`.
        current_version: the project's current version (may be empty).

    Returns:
        The planned-next version string, or None.
    """
    cur = _version_tuple(current_version)
    candidates = []
    for row in version_chain or []:
        status = str(row.get("status", ""))
        if not any(k in status for k in _PLANNED_STATUS_KEYWORDS):
            continue
        vt = _version_tuple(row.get("version", ""))
        if vt is not None:
            candidates.append((vt, str(row["version"])))
    if not candidates:
        return None
    if cur is not None:
        above = [v for vt, v in candidates if vt > cur]
        if above:
            return min(above, key=_version_tuple)
        return None
    return min((v for vt, v in candidates), key=_version_tuple)


def validate_version(target_version: str, current_version: str,
                     version_chain: list) -> dict:
    """Step d — version adaptation: validate the target version.

    Rules (FIX-288 two-layer semantics):
      - ``current_version`` is the PROJECT's current version — the highest
        released row of the plan-tracker roadmap
        (:func:`derive_project_current_version`), never the workflow/plugin
        version;
      - unversioned markers (``未规划版本`` / ``—`` / ...) are allowed;
      - otherwise the target MUST be semver;
      - a semver target LOWER than ``current_version`` is an ERROR;
      - a semver target different from the planned-next roadmap version is a
        WARN issue (advisory — the Coordinator may still choose it). The
        planned-next pick is the lowest planned row above the current
        version (:func:`_planned_next_version` — FIX-288 selection fix).

    Returns:
        dict ``{"target", "current", "planned_next", "issues", "ok"}``.
        ``ok`` is False only when an ERROR issue exists.
    """
    target = str(target_version or "").strip()
    issues = []
    normalized = re.sub(r"[*`]", "", target).strip()
    if normalized in UNVERSIONED_MARKERS:
        planned = _planned_next_version(version_chain, current_version)
        return {
            "target": target, "current": current_version,
            "planned_next": planned, "issues": [], "ok": True,
        }
    if _version_tuple(normalized) is None:
        issues.append(
            "ERROR: 目标版本 {0!r} 不是合法 semver（X.Y.Z）或未规划版本标记"
            .format(target))
        return {
            "target": target, "current": current_version,
            "planned_next": None, "issues": issues, "ok": False,
        }
    if current_version and _version_tuple(current_version) is not None:
        if _version_tuple(normalized) < _version_tuple(current_version):
            issues.append(
                "ERROR: 目标版本 {0} 低于当前版本 {1}".format(
                    normalized, current_version))
    planned = _planned_next_version(version_chain, current_version)
    if planned and normalized != planned:
        issues.append(
            "WARN: 目标版本 {0} 与版本路线图规划的下一个版本 {1} 不一致"
            "（advisory——请确认版本链）".format(
                normalized, planned))
    return {
        "target": target, "current": current_version,
        "planned_next": planned, "issues": issues,
        "ok": not any(i.startswith("ERROR") for i in issues),
    }


def check_conflicts(files: list, records: list, completed_ids: set,
                    in_flight_notes=None) -> list:
    """Step c — same-file conflict check against in-flight triage records.

    Args:
        files: product files the new task will modify (normalized to
            forward slashes).
        records: existing triage records (list of dicts).
        completed_ids: the REL-108 §K2 rule two completion set
            (:func:`completed_task_ids`) — a completed task never conflicts.
            The pre-S8c caller passed "unit ids whose status is completed";
            that whole replacement is gone, so an archived task with no unit,
            a unit-id-different task and an anchored committed row all drop
            out here.
        in_flight_notes: optional ``{task_id: {"reason", "remedy"}}`` for rows
            that are in flight for a non-obvious reason (hand-written
            ``committed`` without the ops anchor — S8c case 6 / S8d). The
            note is copied into the conflict entry.

    Returns:
        list of ``{"task_id", "files", "overlap"}`` for each in-flight task
        whose recorded file set intersects the new task's files. ``files`` is
        the record's FULL file set (the record face); the CLI output narrows
        it to ``overlap`` (S8d).
    """
    def _norm(path):
        return str(path).replace("\\", "/").strip().lower()

    notes = in_flight_notes or {}
    new_files = {_norm(f) for f in (files or []) if str(f).strip()}
    conflicts = []
    for record in records or []:
        task_id = record.get("task_id", "")
        if not task_id or task_id in completed_ids:
            continue
        recorded = {
            _norm(f) for f in (record.get("files") or []) if str(f).strip()}
        overlap = sorted(new_files & recorded)
        if overlap:
            entry = {
                "task_id": task_id,
                "files": sorted(recorded),
                "overlap": overlap,
            }
            note = notes.get(task_id)
            if note:
                entry["reason"] = note["reason"]
                if note.get("remedy"):
                    entry["remedy"] = note["remedy"]
            conflicts.append(entry)
    return conflicts


# ─── Step e (FIX-271 / AUDIT-146 §7.2 R2) ──────────────────────────────────
#
# Execution side-effect signals. D2 root cause: the four legacy steps saw
# only repo-internal file sets, so a task whose acceptance/verification
# executes effects OUTSIDE the repository (installer runs, real profile
# writes, network publishing) was invisible to governance.

# Outside-repo FILE shapes: absolute POSIX root, Windows drive, UNC /
# single-backslash root (drive-relative root), home shorthand,
# environment-variable redirection, parent-directory escape.
_OUTSIDE_REPO_FILE_RE = re.compile(
    r"^(?:[A-Za-z]:[\\/]|\\|~|/|\$|%[^%]*%|\.\.)")

# User-real-environment FILE markers (home directory trees / env-var
# redirected targets under the user's profile).
_REAL_ENV_FILE_RE = re.compile(
    r"(?:^~|/Users/|/home/|\$DSH_HOME|\$HOME|%USERPROFILE%|%APPDATA%)",
    re.IGNORECASE)

# R5-banned unqualified wording (AUDIT-146 D1): the exact phrasings that
# made FEAT-010's acceptance run inside the real ~/.dsh with no isolation.
# IGNORECASE mirrors the file-side ``_REAL_ENV_FILE_RE`` (FIX-273 P3-2):
# Windows env-var names are case-insensitive, so lowercase variants
# (``%userprofile%`` / ``$home``) must not slip through.
#
# Keep the FIX-273 P2-2 conservative substring check for operation wording
# and paths. FIX-641 filters documentary heading citations before this pass.
_REAL_ENV_TEXT_RE = re.compile(
    r"(真实安装|真实环境|真机|用户\s*HOME|HOME\s*下|用户真实环境|"
    r"\$DSH_HOME|\$HOME|%USERPROFILE%|%APPDATA%|~/[^\s，。；)）])",
    re.IGNORECASE)

# Recognize the short headings used by the dispatch and protection guides,
# only as a complete paired label. Other quoted text can describe an action
# (e.g. 「在真实环境运行安装器」) and remains visible to the detector.
_REAL_ENV_HEADING_LABEL = (
    r"[ \t]*(?:#{1,6}[ \t]+)?(?:用户)?真实环境(?:任务|操作防护|命令上报)[ \t]*"
)
_REAL_ENV_QUOTED_HEADING = re.compile("|".join(
    re.escape(left) + _REAL_ENV_HEADING_LABEL + re.escape(right)
    for left, right in (("「", "」"), ("『", "』"), ("“", "”"), ("‘", "’"),
                        ('"', '"'), ("'", "'"), ("`", "`"))
))
_HEADING_REFERENCE_BEFORE = re.compile(r"(?:引用|提及|核对|校对)[ \t]*$")
_HEADING_SECTION_END = re.compile(
    r"[ \t]*(?:(?:一节|小节|章节|段落)(?:的标题)?"
    r"|标题)[ \t]*。?[ \t]*\Z"
)
_HEADING_DOCUMENTARY_AFTER = re.compile(
    r"[ \t]*标题[ \t]*(?:检查|核对|校对)(?:文档|模板)[ \t]*。?[ \t]*\Z"
    r"|[ \t]*之[前后](?:有|新增|插入|补写)[ \t]*`#{1,6}[ \t]+[^`\r\n]+`"
    r"[ \t]*(?:一节|小节|章节|段落)"
)
_HEADING_OPERATION_BEFORE = re.compile(r"(?:执行|运行|开展|进行|启动|完成|安装|写入)[ \t]*$")


def _without_heading_citations(text):
    def replace(match):
        label = match[0]
        before, after = text[:match.start()], text[match.end():]
        if _HEADING_OPERATION_BEFORE.search(before):
            return label
        ends_here = not after.strip(" \t。")
        standalone_heading = ends_here and not before.strip()
        document_reference = (_HEADING_REFERENCE_BEFORE.search(before)
                              and (ends_here or _HEADING_SECTION_END.match(after)))
        if standalone_heading or document_reference or _HEADING_DOCUMENTARY_AFTER.match(after):
            return " "
        return label

    return _REAL_ENV_QUOTED_HEADING.sub(replace, text)


# Outside-repo effect wording — the R2 enumeration: installer execution /
# real profile write / network publishing. The R5-standard wording
# 「隔离环境安装冒烟（环境变量重定向至临时目录）」matches here as an
# outside-repo effect (installer execution, declaration duty) but contains
# no real-env banned wording, so R1 is NOT triggered — isolation
# qualifiers never neutralize the banned words themselves (R5's point is
# to use the standard wording, not qualified real-env wording).
_OUTSIDE_REPO_TEXT_RE = re.compile(
    r"(安装冒烟|安装器|installer|profile\s*写入|网络发布|npm\s+publish)",
    re.IGNORECASE)

# R1 review condition auto-attached to every user-real-environment touch.
_R1_REVIEW_CONDITION = (
    "须满足 R1（三选一：隔离环境重定向 / 事先完整备份+一致性校验 / "
    "用户 ask_user_question 逐项授权）并留痕"
    "（behavior-protocol.md M7.7 / AUDIT-146 / FIX-271）")


def analyze_side_effects(files, reason="", acceptance="", declared=""):
    """Step e — execution side-effect declaration analysis (pure, no I/O).

    Scans the triage inputs (``files`` / rationale / acceptance wording)
    for outside-repo side-effect signals:

      - a file outside the repository (absolute path, UNC /
        single-backslash root, ``~``, ``$VAR``, ``%VAR%``, parent escape)
        is an outside-repo side effect — BOTH the raw string and its
        normalized (backslash → slash) form participate in this judgement
        (FIX-273 P2-1), so no rendering of the same path escapes
        classification. Home-tree / env-var targets additionally count as
        a user REAL-environment touch;
      - R5-banned unqualified wording（真实安装/真实环境/真机/...）in the
        rationale or acceptance is a user REAL-environment touch;
      - installer / network-publish / profile-write wording is an
        outside-repo side effect even when properly isolated (R5 standard
        wording「隔离环境安装冒烟…临时目录…」stays NON-real-env).

    Documentary references to paired heading labels are ignored by the R5
    wording scan. Operation wording and paths, including quoted and negated
    examples such as 「禁止修改 %USERPROFILE%」, remain conservative. File
    targets are classified independently by shape. An explicit declaration
    satisfies the declaration duty and preserves any detected R1 condition.

    Args:
        files: product files the task will modify.
        reason: triage rationale text.
        acceptance: acceptance-criteria text (R5 wording detection input).
        declared: the task's side-effect declaration (surface + blast
            radius). Non-empty satisfies the declaration duty.

    Returns:
        dict ``{"detected", "touches_real_env", "requires_r1",
        "declared", "blast_radius", "review_conditions", "issues"}``.
        ``issues`` holds WARN strings (advisory — WARN 起步，不得静默);
        a real-env touch always carries the R1 review condition.
    """
    files = [str(f) for f in (files or []) if str(f).strip()]
    declared = str(declared or "").strip()

    blast_radius = []
    real_env = False
    outside_repo = False

    for f in files:
        normalized = f.replace("\\", "/")
        # Both the raw string AND the normalized form participate in the
        # outside-repo judgement (FIX-273 P2-1): backslash-rooted forms
        # (UNC `\\server\share`, single-backslash roots `\Users\...`) match
        # the ``\\`` branch raw, `/`-rooted forms match after normalization
        # — the dual check mirrors the real-env dual search below so no
        # rendering of the same path escapes classification.
        if _OUTSIDE_REPO_FILE_RE.match(f) or _OUTSIDE_REPO_FILE_RE.match(
                normalized):
            outside_repo = True
            if _REAL_ENV_FILE_RE.search(f) or _REAL_ENV_FILE_RE.search(
                    normalized):
                real_env = True
                blast_radius.append(
                    "用户真实环境文件目标（HOME/环境变量重定向）：{0}".format(f))
            else:
                blast_radius.append(
                    "仓库外文件目标（绝对路径/父目录逃逸）：{0}".format(f))

    reason_text, acceptance_text = str(reason or ""), str(acceptance or "")
    blob = "{0} {1}".format(reason_text, acceptance_text)
    matched_outside = sorted({m.group(0) for m in
                              _OUTSIDE_REPO_TEXT_RE.finditer(blob)})
    # An operation described alongside the title keeps the R5 wording
    # visible. A declaration affects warnings below, independent of R1.
    real_env_text = blob if matched_outside else " ".join(
        _without_heading_citations(text) for text in (reason_text, acceptance_text))
    matched_real = sorted({m.group(0) for m in
                           _REAL_ENV_TEXT_RE.finditer(real_env_text)})

    if matched_real:
        real_env = True
        outside_repo = True
        blast_radius.append(
            "输入含真实环境操作措辞（R5 禁令词）：{0}".format(
                "、".join(matched_real)))
    if matched_outside:
        outside_repo = True
        blast_radius.append(
            "输入含仓库外副作用措辞（安装器/发布/profile 写入）：{0}".format(
                "、".join(matched_outside)))

    issues = []
    if outside_repo and not declared:
        issues.append(
            "WARN: R2 执行副作用声明缺失——triage 输入检测到仓库外副作用"
            "信号（{0}）但未声明副作用面与爆炸半径（--side-effects；"
            "AUDIT-146 / FIX-271）".format("；".join(blast_radius)))
    if real_env and not declared:
        issues.append(
            "WARN: 触及用户真实环境——未声明且须满足 R1（三选一）方可执行"
            "（AUDIT-146 / FIX-271 / behavior-protocol.md M7.7）")

    review_conditions = [_R1_REVIEW_CONDITION] if real_env else []

    return {
        "detected": outside_repo,
        "touches_real_env": real_env,
        "requires_r1": real_env,
        "declared": declared,
        "blast_radius": blast_radius,
        "review_conditions": review_conditions,
        "issues": issues,
    }


def prepare_intake_report_record(record, warnings, *, filename=None):
    """Keep usable conflict paths without discarding an intake record's other facts."""
    if "files" not in record:
        return record
    paths = record["files"]
    if isinstance(paths, list):
        usable = [path for path in paths if isinstance(path, str)]
        if len(usable) == len(paths):
            return record
        issue = "含非字符串路径，已忽略无效成员"
    else:
        usable = []
        issue = "不是路径列表，已忽略该字段"
    source = filename or Path(str(record.get("_record_path") or record.get("task_id") or "受理记录")).name
    warnings.append(f"[WARN] {source} 的 files {issue}")
    return {**record, "files": usable}


def load_triage_records(governance_dir, *, warnings=None) -> list:
    """Load all existing triage records under ``<governance_dir>/change-triage``.

    An optional warnings list receives dependency-source diagnostics for the
    priority snapshot, while the conflict check reuses the same records.

    Returns:
        list of record dicts; malformed JSON files are skipped (Check 32
        flags them separately). The ``*.json`` glob deliberately matches
        ONLY triage records — the demand-revision event streams
        (``*.demand-revisions.jsonl``, :func:`load_demand_revisions`) are a
        separate file class and never leak in here (ADR-021 §2.2.1 F-P1-3).
    """
    records = []
    rec_dir = Path(governance_dir) / TRIAGE_SUBDIR
    try:
        paths = sorted(path for path in rec_dir.iterdir() if path.suffix == ".json")
    except OSError as exc:
        if warnings is not None:
            warnings.append(f"[WARN] change-triage 依赖来源不可读：{exc}")
        return records
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("task_id"), str):
                raise ValueError("缺少任务标识")
        except (OSError, ValueError, RecursionError) as exc:
            if warnings is not None:
                warnings.append(f"[WARN] {path.name} 受理记录不可读：{exc}")
            continue
        payload["_record_path"] = str(path)
        records.append(payload)
    return records


# ─── FEAT-077 增量 / ADR-021 §2.2.1 — demand_source 修订通道（F-P1-3，R1 a）───
#
# append-only 事件流：`.governance/change-triage/{TASK_ID}.demand-revisions.jsonl`
# ——triage record 本体不可变原则不破（修订不触碰 record，只追加事件行）。
# 事件 schema（ADR §2.2.1）：
#   {"event_id", "task_id", "from", "to",
#    "basis_kind": "user-quote|dec-ref|session-record",
#    "demand_basis", "revised_by", "revised_at"}
# `from` 由写入器从当前 resolve 结果派生（调用方不传——防伪造起点）；
# `to` 必须三枚举之一；`demand_basis` 必填非空（修订即重新主张需求源，
# 溯源义务与初次标注相同——BC-4 审计链：事件不可变 + 带溯源）。
DEMAND_REVISION_SUFFIX = ".demand-revisions.jsonl"
BASIS_KINDS = ("user-quote", "dec-ref", "session-record")


def load_demand_revisions(governance_dir) -> list:
    """Load ALL demand-revision events under ``change-triage/`` (never raises).

    Streams ``*.demand-revisions.jsonl`` in sorted-path order, then line
    order — within one task's single stream, line order IS chronological
    order (append-only), so ``resolve_demand_source`` takes the LAST valid
    event of a task as the latest revision. Malformed lines/files are
    skipped (conservative; never raises).

    Returns:
        list of event dicts (raw schema above).
    """
    events = []
    rec_dir = Path(governance_dir) / TRIAGE_SUBDIR
    if not rec_dir.is_dir():
        return events
    for path in sorted(rec_dir.glob("*" + DEMAND_REVISION_SUFFIX)):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
    return events


def _revision_evidence_row(event: dict, artifacts_name: str,
                           date_str: str) -> str:
    """Evidence-log row for one demand-revision event (10-column shape).

    Mirrors :func:`_evidence_row`'s column contract: | id | task_ref | type
    | description | basis | artifacts | actor | date | gate | conclusion |.
    The description carries the drift arrow + 〔中文需求源〕 marker INSIDE
    the cell (column count unchanged — FIX-278 G3 guard stays satisfied).
    """
    to = str(event.get("to", ""))
    cells = [
        str(event.get("event_id", "")),
        str(event.get("task_id", "")),
        "变更控制",
        "demand_source 修订 {0}→{1}（basis_kind={2}）〔{3}〕".format(
            event.get("from", ""), to,
            event.get("basis_kind", ""),
            DEMAND_SOURCE_ZH.get(to, "")),
        "事实依据：{0}".format(event.get("demand_basis", "")),
        artifacts_name,
        str(event.get("revised_by", "") or "demand-revision"),
        date_str,
        "G11",
        "REVISED",
    ]
    return "| " + " | ".join(cells) + " |\n"


def append_demand_revision(*, task_id: str, to: str, demand_basis: str,
                           basis_kind: str = "session-record",
                           revised_by: str = "", governance_dir,
                           records_dir=None, evidence_path=None,
                           now=None) -> dict:
    """Append one demand_source revision event (ADR-021 §2.2.1 F-P1-3).

    Append-only event stream — the immutable triage record is NEVER
    touched; the revision lands as one JSON line in
    ``change-triage/{TASK_ID}.demand-revisions.jsonl`` plus a machine
    evidence row (窗口期补救路径的机写留痕，ADR §2.2.1 L131).

    Fail-closed validation (Never-raises — ``{"error": ...}`` dicts, the
    CLI thin entry maps to exit 2):

      - malformed ``task_id``;
      - **the task MUST already have a triage record** (revising a
        nonexistent task → error — provenance lifecycle rides on an
        existing intake);
      - ``to`` outside the three-value enum (case-insensitively
        normalized, like :func:`run_triage`);
      - ``demand_basis`` empty/whitespace (溯源义务与初次标注相同——BC-4);
      - ``basis_kind`` outside ``user-quote|dec-ref|session-record``.

    ``from`` is DERIVED BY THE WRITER from the current resolve result
    (latest revision event > triage record; the caller cannot supply it —
    a forged origin is unrepresentable). Best-effort all-or-nothing: if
    the evidence append fails after the event line landed, the stream is
    rolled back to its prior length (a failed revision leaves no
    half-written state; the rollback itself failing is disclosed in the
    returned error).

    Args:
        task_id: the task whose provenance is revised (must have a record).
        to: target demand_source (three-value enum, case-insensitive).
        demand_basis: traceability basis (REQUIRED non-empty).
        basis_kind: one of ``user-quote`` / ``dec-ref`` / ``session-record``
            (default ``session-record``).
        revised_by: actor annotation (e.g. ``"Coordinator"``).
        governance_dir: ``.governance`` directory.
        records_dir / evidence_path: explicit overrides for tests.
        now: injectable clock (tests); default ``datetime.now()``.

    Returns:
        dict summary (``event_id`` / ``task_id`` / ``from`` / ``to`` /
        ``path`` / ``events_total`` / ``evidence_row_written`` /
        ``written``). ``error`` key present on fail-closed input. Never
        raises.
    """
    task_id = str(task_id or "").strip()
    if not _TASK_ID_RE.match(task_id):
        return refused("task_id must match PREFIX-NNN (e.g. FIX-241)")
    to = str(to or "").strip().lower()
    if to not in DEMAND_SOURCES:
        return refused("revision target 'to' must be one of "
                         "user-named/active-defect/machine-signal (got "
                         "{0!r}) — ADR-021 §2.2.1 修订通道 fail-closed"
                         .format(to))
    from ledger_identifiers import control_character_refusal

    raw_basis = str(demand_basis or "")
    raw_actor = str(revised_by or "")
    refusal = control_character_refusal(("--basis", raw_basis), ("--authorized-by", raw_actor))
    if refusal:
        return refusal.envelope()
    demand_basis = raw_basis.strip()
    if not demand_basis:
        return refused("demand_basis is required for a demand_source "
                         "revision（修订即重新主张需求源，溯源义务与初次"
                         "标注相同——BC-4；ADR-021 §2.2.1）")
    basis_kind = str(basis_kind or "session-record").strip().lower()
    if basis_kind not in BASIS_KINDS:
        return refused("basis_kind must be one of user-quote/dec-ref/"
                         "session-record (got {0!r}) — ADR-021 §2.2.1"
                         .format(basis_kind))
    revised_by = raw_actor.strip()

    if records_dir is None:
        records_dir = Path(governance_dir) / TRIAGE_SUBDIR
    records_dir = Path(records_dir)
    record_path = records_dir / "{0}.json".format(task_id)
    if not record_path.is_file():
        return refused("task {0} has no triage record — a demand_source "
                         "revision rides on an existing intake (revising a "
                         "nonexistent task is fail-closed; ADR-021 §2.2.1)"
                         .format(task_id))

    # `from` derivation — the WRITER resolves the current effective value
    # (latest revision event > triage record; 行内标注 lives in the
    # plan-tracker md and is the tpa layer's concern, not the writer's).
    records = load_triage_records(governance_dir)
    events = load_demand_revisions(governance_dir)
    from_value = task_priority.resolve_demand_source(
        task_id, task_priority.DEMAND_SOURCE_LEGACY, records, events)
    seq = len([e for e in events
               if isinstance(e, dict)
               and str(e.get("task_id", "")) == task_id]) + 1

    moment = now if now is not None else datetime.now()
    event = {
        "event_id": "DSR-{0}-{1:03d}".format(task_id, seq),
        "task_id": task_id,
        "from": from_value,
        "to": to,
        "basis_kind": basis_kind,
        "demand_basis": demand_basis,
        "revised_by": revised_by,
        "revised_at": moment.replace(microsecond=0).isoformat(),
    }

    events_path = records_dir / "{0}{1}".format(task_id,
                                                DEMAND_REVISION_SUFFIX)
    created = not events_path.exists()
    prior_size = events_path.stat().st_size if not created else 0
    try:
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as exc:
        return refused("cannot append demand-revision event: {0}".format(
            exc))

    if evidence_path is None:
        evidence_path = Path(governance_dir) / "evidence-log.md"
    evidence_path = Path(evidence_path)
    try:
        with evidence_path.open("a", encoding="utf-8") as fh:
            fh.write("\n" + _revision_evidence_row(
                event, events_path.name, moment.date().isoformat()))
    except OSError as exc:
        # Best-effort all-or-nothing: roll the just-appended event line
        # back so no revision lands without its evidence trail.
        try:
            if created:
                events_path.unlink()
            else:
                with events_path.open("r+b") as fh:
                    fh.truncate(prior_size)
        except OSError:
            pass  # disclosed below — never silently swallowed
        return refused("cannot append revision evidence row: {0} (the "
                         "event line was rolled back; if the stream still "
                         "shows the event, remove the trailing line "
                         "manually)".format(exc))

    return {
        "event_id": event["event_id"],
        "task_id": task_id,
        "from": from_value,
        "to": to,
        "basis_kind": basis_kind,
        "path": str(events_path),
        "events_total": seq,
        "evidence_row_written": True,
        "written": True,
    }


# ─── FEAT-013 (RISK-046 root-cause fix) — dispatch-lock write API ───────────


def _normalize_lock_path(path) -> str:
    """Repo-relative lock key: backslash → slash, trimmed."""
    return str(path or "").replace("\\", "/").strip()


def cross_check_triage_files(task_id, lock_files, records, today):
    """FEAT-013 face 2 (pure) — same-day change-triage files cross-check.

    RISK-046 ②: the hand-assembled lock file set could drift from the
    same-day triage record's ``files`` declaration with no detection.
    When a change-triage record exists for ``task_id`` AND its
    ``created_at`` equals ``today`` (同期=当日), the declared file sets
    are compared (case-insensitive, slash-normalized).

    Args:
        task_id: the dispatch-lock task id.
        lock_files: the lock file set about to be written.
        records: triage records (list of dicts,
            :func:`load_triage_records` shape).
        today: ISO date string the lock write happens on.

    Returns:
        None when there is no same-day record for the task (silent —
        nothing to cross-check), else a dict with ``triage_created_at``,
        ``triage_files``, ``lock_files``, ``lock_only``, ``triage_only``
        and ``matches``.
    """
    def _norm(path):
        return _normalize_lock_path(path).lower()

    record = None
    for candidate in records or []:
        if str(candidate.get("task_id", "")) == str(task_id):
            record = candidate
            break
    if record is None:
        return None
    created_at = str(record.get("created_at", ""))
    if created_at != str(today):
        return None
    triage_files = sorted({
        _norm(f) for f in (record.get("files") or [])
        if _normalize_lock_path(f)})
    lock_set = sorted({
        _norm(f) for f in (lock_files or []) if _normalize_lock_path(f)})
    lock_only = sorted(set(lock_set) - set(triage_files))
    triage_only = sorted(set(triage_files) - set(lock_set))
    return {
        "task_id": str(task_id),
        "triage_created_at": created_at,
        "triage_files": triage_files,
        "lock_files": lock_set,
        "lock_only": lock_only,
        "triage_only": triage_only,
        "matches": not lock_only and not triage_only,
    }


def _lock_entry_expired(entry, moment):
    """Compatibility alias for :func:`governance_store.lock_entry_expired`.

    FIX-709 G7: the expiry judgment has ONE implementation (the lock family's
    ``governance_store.lock_entry_expired``) consumed by acquisition,
    ``locks-amend`` and Check 26; this name stays for existing callers/tests.
    The reading (ignorance and non-positive TTL are NOT an expiry) and the
    never-raises contract live in the implementation's docstring.
    """
    from governance_store import lock_entry_expired

    return lock_entry_expired(entry, moment)


#: Max wait for the lock-family target lock.  Contention is surfaced as the
#: family's ``lock_contention`` refusal, never an unbounded retry.
_ACQUIRE_LOCK_TIMEOUT_SECONDS = 10.0


def _lock_store_refusal(exc):
    """One refusal envelope for a target-lock ``StoreError``.

    Both acquisition phases (scaffold creation and the in-lock body) surface
    the family's refusal through this single handler (review R18 N-2).
    """
    payload = exc.payload
    return refused(payload.get("detail", str(exc)),
                   code=payload.get("code", "command_refused"))


def _acquire_dispatch_input_refusal(*, task_id, files, expected_new,
                                    agent_role, coordinator_session,
                                    description, ttl_seconds, ttl_reason):
    """The pure-input validation of dispatch-lock acquisition.

    REL-115 WDR2 (P3 被拒零写): everything here is decidable from the inputs
    alone — task id shape, control characters in any scalar / file argument,
    non-empty file list, ``expected_new`` ⊆ ``files``, positive integer TTL.
    It runs BEFORE the ledger target lock is taken (inside
    :func:`acquire_dispatch_locks`, so a refused call creates nothing, not
    even ``.governance-store-locks``) and again inside the lock as
    defense-in-depth.  Returns ``(refusal_payload, None)`` or
    ``(None, normalized)``; the refusal envelopes are the same ones the
    in-lock body returned before.

    REL-115 WDR2R (review WDR2-F1): the file arguments are read ONCE into the
    raw-spelling snapshots ``raw_files`` / ``raw_new`` (after the task-id
    check, so an invalid task id never consumes them).  The wrapper hands
    those snapshots to the in-lock call — the same validation then reads the
    same data, so a one-shot iterator (generator / ``iter(...)``) is not
    exhausted by the pre-lock pass.
    """
    task_id = str(task_id or "").strip()
    if not _TASK_ID_RE.match(task_id):
        return refused("task_id must match PREFIX-NNN (e.g. FIX-210)"), None

    from ledger_identifiers import control_character_refusal

    raw_files = [str(path or "") for path in (files or [])]
    raw_new = [str(path or "") for path in (expected_new or [])]
    agent_role = str(agent_role or "")
    coordinator_session = str(coordinator_session or "")
    description = str(description or "")
    ttl_reason = str(ttl_reason or "")
    refusal = control_character_refusal(
        ("--role", agent_role), ("--session", coordinator_session),
        ("--description", description), ("--ttl-reason", ttl_reason),
        ("--files", raw_files), ("--expected-new", raw_new))
    if refusal:
        return refusal.envelope(), None
    lock_files = [_normalize_lock_path(f) for f in raw_files]
    lock_files = [f for f in lock_files if f]
    if not lock_files:
        return (refused("files is required and must be non-empty — a "
                        "dispatch lock without targets is RISK-046 drift"),
                None)
    new_files = {_normalize_lock_path(f) for f in raw_new}
    new_files.discard("")
    unknown = sorted(new_files - set(lock_files))
    if unknown:
        return (refused("expected_new must be a subset of files — "
                        "undeclared target(s): {0}".format(
                            ", ".join(unknown))), None)

    try:
        ttl_seconds = int(ttl_seconds)
    except (TypeError, ValueError):
        return refused("ttl_seconds must be an integer"), None
    if ttl_seconds <= 0:
        return (refused("ttl_seconds must be positive (got {0})".format(
            ttl_seconds)), None)
    return None, {
        "task_id": task_id,
        "raw_files": raw_files,
        "raw_new": raw_new,
        "agent_role": agent_role,
        "coordinator_session": coordinator_session,
        "description": description,
        "ttl_reason": ttl_reason,
        "lock_files": lock_files,
        "new_files": new_files,
        "ttl_seconds": ttl_seconds,
    }


def acquire_dispatch_locks(*, task_id, files, expected_new=None,
                           agent_role="Developer", coordinator_session="",
                           description="",
                           ttl_seconds=DEFAULT_LOCK_TTL_SECONDS,
                           ttl_reason="", governance_dir, repo_root=None,
                           now=None, locks_path=None) -> dict:
    """FEAT-013 dispatch-lock acquisition, serialized under the family lock.

    FIX-709 (review G5 N-6): the read/judge/write sequence runs under the
    SAME cross-process target lock the ``locks-extend`` / ``locks-amend`` /
    ``locks-release`` family uses (``governance_store.TargetLock`` on the
    agent-locks target), and the write is the family's atomic
    ``atomic_write_bytes``.  Two tasks taking over the same expired target
    therefore cannot both win: the second re-reads the world after the first
    releases the lock and is refused as an active conflict.  Lock contention
    is returned in this acquisition's own envelope carrying the family's
    ``lock_contention`` code, not retried forever.  Only the target lock is
    taken here (no ledger), so the family's "record target first, ledger
    second" order is not nested.

    Validation order and every other behaviour are those of
    :func:`_acquire_dispatch_locks_under_lock`; the wrapper adds ONE earlier
    step before that order starts — the lock file's parent directory must
    already exist (a missing parent is refused, never created).  An
    ``OSError`` while creating the target-lock scaffold leaves through the
    same refusal envelope as a write failure (review G5 N-1), never as a
    traceback.

    REL-115 WDR2 (P3 被拒零写): every refusal that is decidable from the
    inputs alone (task id shape, control characters, file list /
    ``expected_new`` shape, TTL) is returned BEFORE the ledger target lock is
    taken — a refused call must not create the ``.governance-store-locks``
    scaffold either.  The same validation runs again inside the lock as
    defense-in-depth.  REL-115 WDR2R (review WDR2-F1): the pre-lock pass
    snapshots the raw-spelling file arguments ONCE; the in-lock pass receives
    those snapshots instead of the original objects, so a one-shot iterator
    (generator / ``iter(...)``) is not emptied by the first traversal.
    """
    target = (Path(locks_path) if locks_path is not None
              else Path(governance_dir) / LOCK_FILE_NAME)
    if not target.parent.is_dir():
        # Preserve the fail-closed refusal the old direct write produced:
        # never let the lock scaffolding create a mistyped parent directory.
        # The root hint is the same best-effort annotation as the write path.
        exc = FileNotFoundError(2, "No such file or directory", str(target))
        payload = refused("cannot write agent-locks.json: {0}".format(exc))
        from governance_store import root_hint_for_refusal

        hint = root_hint_for_refusal(target)
        if hint is not None:
            payload["details"].update(hint["details"])
            payload["remedy"] = hint["remedy"]
        return payload
    refusal, normalized = _acquire_dispatch_input_refusal(
        task_id=task_id, files=files, expected_new=expected_new,
        agent_role=agent_role, coordinator_session=coordinator_session,
        description=description, ttl_seconds=ttl_seconds,
        ttl_reason=ttl_reason)
    if refusal is not None:
        return refusal
    from governance_store import StoreError, TargetLock

    # Review GXN N-1: only the scaffold's own creation (mkdir in
    # ``TargetLock.__init__``, os.open/os.write in ``__enter__``) is
    # reported as "cannot write the lock file".  The in-lock body runs
    # outside this branch, so an unrelated OSError there is not mislabelled.
    try:
        lock = TargetLock(target, _ACQUIRE_LOCK_TIMEOUT_SECONDS)
        lock.__enter__()
    except StoreError as exc:
        return _lock_store_refusal(exc)
    except OSError as exc:
        from governance_store import root_hint_for_refusal

        payload = refused("cannot write agent-locks.json: {0}".format(exc))
        hint = root_hint_for_refusal(target)
        if hint is not None:
            payload["details"].update(hint["details"])
            payload["remedy"] = hint["remedy"]
        return payload
    try:
        # REL-115 WDR2R (review WDR2-F1): the in-lock validation reads the
        # SAME snapshot the pre-lock pass consumed — a one-shot iterator
        # (generator / iter(...)) is therefore not exhausted by the first
        # pass, and the raw spelling reaches the control-character check both
        # times unchanged (no second normalization).
        return _acquire_dispatch_locks_under_lock(
            task_id=normalized["task_id"],
            files=normalized["raw_files"],
            expected_new=normalized["raw_new"],
            agent_role=normalized["agent_role"],
            coordinator_session=normalized["coordinator_session"],
            description=normalized["description"],
            ttl_seconds=normalized["ttl_seconds"],
            ttl_reason=normalized["ttl_reason"],
            governance_dir=governance_dir,
            repo_root=repo_root, now=now, locks_path=target)
    except StoreError as exc:
        return _lock_store_refusal(exc)
    finally:
        lock.__exit__(None, None, None)


def _acquire_dispatch_locks_under_lock(*, task_id, files, expected_new=None,
                                       agent_role="Developer",
                                       coordinator_session="",
                                       description="",
                                       ttl_seconds=DEFAULT_LOCK_TTL_SECONDS,
                                       ttl_reason="", governance_dir,
                                       repo_root=None, now=None,
                                       locks_path=None) -> dict:
    """FEAT-013 — machine dispatch-lock acquisition with write-time checks.

    RISK-046 root cause: the Coordinator hand-assembled
    ``agent-locks.json`` with no write-time validation, so a typo'd /
    placeholder / not-yet-created path entered ``file_locks`` directly
    (a lock on a nonexistent file protects nothing once the real file
    appears), and the lock set could drift from the same-day triage
    record's ``files``. This API is the only sanctioned acquisition path
    (CLI ``agent-locks-acquire``; behavior protocol M7.6a forbids
    hand-writing the lock file).

    Validation order (fail-closed — NOTHING is written on any error):

      1. task id shape (``PREFIX-NNN``), non-empty file list,
         ``expected_new`` ⊆ ``files``, positive integer TTL;
      2. the existing lock file must be structurally sane (valid JSON,
         dict ``active_tasks`` / ``file_locks``) — a corrupt file is
         never merged into;
      3. duplicate-task guard — the task must not already hold an
         active lock (release first, M7.6a);
      4. cross-task conflict guard — a target already locked by another
         active task is refused (the writer never creates the
         ``multi_lock_conflict`` Check 26 flags as BLOCKING); an entry whose
         ``locked_at + ttl_seconds`` has already passed is stale residue,
         not a live holder — it is taken over and disclosed
         (FIX-709 / design 7.2);
      5. **face 1** path existence — every target must be an existing
         file under ``repo_root`` unless declared in ``expected_new``
         (the pre-created-file exemption, persisted as
         ``expected_new: true`` on that lock entry);
      6. **face 2** same-day cross-check — a ``files`` mismatch against
         the same-day triage record is a WARN in the returned summary
         (disclosed by the CLI on stderr; NEVER blocking: triage
         precedes the lock and the lock may legitimately carry
         dispatch-preauthorized extensions — the drift must be SEEN).

    Args:
        task_id: dispatch task id (PREFIX-NNN).
        files: repo-relative lock targets (backslashes normalized).
        expected_new: subset of ``files`` the task will create (not on
            disk yet) — the RISK-046 ① exemption channel.
        agent_role / coordinator_session / description: active_tasks
            entry metadata (Check 26 required fields included).
        ttl_seconds / ttl_reason: file_locks TTL fields.
        governance_dir: ``.governance`` directory (locks + triage
            records live under it).
        repo_root: base for existence checks (default: cwd).
        now: injectable clock (tests); default ``datetime.now()``.
        locks_path: explicit lock-file override (tests).

    Returns:
        dict summary (``locks_path`` / ``lock_files`` / ``expected_new``
        / ``cross_check`` / ``warnings`` / ``written``); ``error`` key
        present on fail-closed input. Never raises.
    """
    # The pure-input validation is shared with the wrapper (REL-115 WDR2):
    # the wrapper runs it BEFORE the ledger target lock is taken so a refused
    # call creates nothing; here it runs again as defense-in-depth.
    refusal, normalized = _acquire_dispatch_input_refusal(
        task_id=task_id, files=files, expected_new=expected_new,
        agent_role=agent_role, coordinator_session=coordinator_session,
        description=description, ttl_seconds=ttl_seconds,
        ttl_reason=ttl_reason)
    if refusal is not None:
        return refusal
    task_id = normalized["task_id"]
    agent_role = normalized["agent_role"]
    coordinator_session = normalized["coordinator_session"]
    description = normalized["description"]
    ttl_reason = normalized["ttl_reason"]
    lock_files = normalized["lock_files"]
    new_files = normalized["new_files"]
    ttl_seconds = normalized["ttl_seconds"]

    if locks_path is None:
        locks_path = Path(governance_dir) / LOCK_FILE_NAME
    locks_path = Path(locks_path)

    data = {"active_tasks": {}, "file_locks": {}}
    if locks_path.is_file():
        try:
            loaded = json.loads(locks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return refused("agent-locks.json is unreadable ({0}) — "
                             "refusing to merge fail-closed; fix or remove "
                             "the file first".format(exc))
        if not isinstance(loaded, dict):
            return refused("agent-locks.json root must be a JSON object "
                             "— refusing to merge fail-closed")
        for key in ("active_tasks", "file_locks"):
            value = loaded.get(key, {})
            if not isinstance(value, dict):
                return refused("agent-locks.json '{0}' must be a JSON "
                                 "object — refusing to merge "
                                 "fail-closed".format(key))
            data[key] = dict(value)
        for file_path, entry in data["file_locks"].items():
            if isinstance(entry, dict) and "locked_by" in entry and not (
                    isinstance(entry["locked_by"], str)
                    and entry["locked_by"].strip()):
                # FIX-709 G7R (review G7-N1): the holder field is a task-id
                # string — a malformed shape is refused fail-closed here
                # (never read as "no active holder" nor hashed later).
                return refused(
                    "agent-locks.json file_locks['{0}'].locked_by must be a "
                    "non-empty string — refusing to merge fail-closed".format(
                        file_path))

    if task_id in data["active_tasks"]:
        return refused("task {0} already holds an active dispatch lock "
                         "— release it before re-acquiring (M7.6a)".format(
                             task_id))

    moment = now if now is not None else datetime.now()
    from governance_store import (lock_entry_expired,
                                  reclaimed_expired_lock_warning)

    held = []
    reclaimed = []
    for f in lock_files:
        entry = data["file_locks"].get(f)
        if not (isinstance(entry, dict)
                and entry.get("locked_by")
                and entry.get("locked_by") != task_id):
            continue
        if lock_entry_expired(entry, moment):
            # FIX-709 (design 7.2): an expired entry is takeover-able.  The
            # holder is disclosed as ``reclaimed_expired_lock`` below — the
            # takeover must be visible, never a silent overwrite.
            reclaimed.append((f, entry))
            continue
        held.append("{0} (locked_by {1})".format(
            f, entry.get("locked_by")))
    if held:
        return refused("file lock conflict — target(s) already locked by "
                         "another active task: {0}; serialize or isolate "
                         "(worktree) per M7.6".format("; ".join(held)))

    # Face 1 — pre-write path existence validation (RISK-046 ①).
    repo_root = Path(repo_root) if repo_root is not None else Path.cwd()
    missing = [f for f in lock_files
               if f not in new_files and not (repo_root / f).is_file()]
    if missing:
        return refused("lock target(s) do not exist as files — {0}. "
                         "先创建文件或修正路径；若该文件是本任务将新建的预创建"
                         "目标，须显式声明 expected_new（CLI --expected-new，"
                         "锁条目落 expected_new: true）——FEAT-013 / RISK-046 "
                         "写前校验：拒绝锁定不存在的路径".format(
                             "; ".join(missing)))

    # Face 2 — same-day change-triage files cross-check (RISK-046 ②).
    today = moment.date().isoformat()
    cross = cross_check_triage_files(
        task_id, lock_files, load_triage_records(governance_dir), today)
    warnings = [
        # FIX-709 G7: ONE disclosure formatter shared with locks-amend, and it
        # describes the actual state — the release-before-re-acquire rule is
        # M7.6a (M7.6 is the lock protocol itself).
        reclaimed_expired_lock_warning(
            f, entry, task_id,
            holder_has_active_entry=entry.get("locked_by") in data["active_tasks"])
        for f, entry in reclaimed
    ]
    if cross is not None and not cross["matches"]:
        warnings.append(
            "WARN: 派发锁 files 与同期 change-triage 记录（change-triage/"
            "{0}.json，created_at {1}）不一致——锁独有: {2}；triage 独有: "
            "{3}（advisory 不阻断：triage 先于锁且锁可含派发预授权扩展，"
            "差异需人看见——RISK-046 / FEAT-013）".format(
                task_id, cross["triage_created_at"],
                ", ".join(cross["lock_only"]) or "—",
                ", ".join(cross["triage_only"]) or "—"))

    timestamp = moment.replace(microsecond=0).isoformat()
    data["active_tasks"][task_id] = {
        "agent_role": agent_role,
        "spawned_at": timestamp,
        "coordinator_session": coordinator_session,
        "target_files": list(lock_files),
        "description": description,
        "acquired": timestamp,
        "files": list(lock_files),
    }
    for f in lock_files:
        entry = {
            "locked_by": task_id,
            "locked_at": timestamp,
            "ttl_seconds": ttl_seconds,
            "ttl_reason": ttl_reason,
        }
        if f in new_files:
            entry["expected_new"] = True
        data["file_locks"][f] = entry

    try:
        # FIX-709 (review G5 N-6): the lock-family atomic write, under the
        # same target lock the read/judge above ran in.
        from governance_store import atomic_write_bytes

        atomic_write_bytes(
            locks_path,
            (json.dumps(data, ensure_ascii=False, indent=4) + "\n")
            .encode("utf-8"))
    except OSError as exc:
        from governance_store import root_hint_for_refusal

        payload = refused("cannot write agent-locks.json: {0}".format(exc))
        hint = root_hint_for_refusal(locks_path)
        if hint is not None:
            payload["details"].update(hint["details"])
            payload["remedy"] = hint["remedy"]
        return payload

    return {
        "task_id": task_id,
        "locks_path": str(locks_path),
        "lock_files": list(lock_files),
        "expected_new": sorted(new_files),
        "active_task_count": len(data["active_tasks"]),
        "file_lock_count": len(data["file_locks"]),
        "cross_check": cross,
        "warnings": warnings,
        "written": True,
    }


def agent_locks_acquire_cli(args, *, governance_dir, repo_root,
                            post_write_check=None):
    """FEAT-013 thin-entry glue — the ``agent-locks-acquire`` CLI body.

    All validation/writing lives in :func:`acquire_dispatch_locks`; this
    glue parses the comma lists, prints the JSON summary, discloses WARNs
    on stderr (WARN 起步，不得静默 — never silent, never blocking) and
    exits 2 fail-closed on any error. ``post_write_check`` (injected by
    the engine wrapper = ``verify_workflow.check_agent_locks_format``,
    Check 26) re-validates the just-written file — the writer proves its
    own output against the SAME schema the FEAT-011 guard consumes (no
    second schema definition); a post-write violation also exits 2.
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    from ledger_identifiers import control_character_refusal

    files = getattr(args, "files", "")
    expected_new = getattr(args, "expected_new", "")
    # This boundary sees the original spelling before split_cli_items strips it.
    refusal = control_character_refusal(("--files", files), ("--expected-new", expected_new))
    if refusal:
        print(json.dumps(refusal.envelope(), ensure_ascii=False, indent=2))
        sys.exit(2)
    summary = acquire_dispatch_locks(
        task_id=getattr(args, "task", ""),
        files=split_cli_items(files),
        expected_new=split_cli_items(expected_new),
        agent_role=getattr(args, "role", "") or "Developer",
        coordinator_session=getattr(args, "session", "") or "",
        description=getattr(args, "description", "") or "",
        ttl_seconds=getattr(args, "ttl", DEFAULT_LOCK_TTL_SECONDS),
        ttl_reason=getattr(args, "ttl_reason", "") or "",
        governance_dir=governance_dir,
        repo_root=repo_root,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary.get("error"):
        sys.exit(2)
    for warning in summary.get("warnings", []):
        print(warning, file=sys.stderr)
    if post_write_check is not None:
        issues = post_write_check()
        if issues:
            for issue in issues:
                print("agent-locks-acquire write guard: {0}".format(
                    issue.get("detail", issue)), file=sys.stderr)
            print("agent-locks-acquire write guard: the just-written "
                  "agent-locks.json violates the Check 26 schema — fix the "
                  "input and re-run; nothing else was written",
                  file=sys.stderr)
            sys.exit(2)


def _evidence_row(task_id: str, record_name: str, date_str: str,
                  demand_zh: str = "") -> tuple[str, list[str]]:
    """Evidence-log row in the machine-write contract (mirrors review_record).

    Column shape: | id | task_ref | type | description | basis | artifacts |
    actor | date | gate | conclusion |. The description carries no ISO date
    and no conclusion token so live collectors land on the real columns.

    FEAT-077 / ADR-021 §2.2.1 验收判据 3: the declared demand_source appends
    its 〔中文需求源〕 marker INSIDE the description cell (additive text —
    column count unchanged, the FIX-278 G3 write guard stays satisfied).
    Under the 窗口协议 (Coordinator R0 P1-2) the intake always resolves to
    a valid enum value (default machine-signal), so every record row
    carries its marker.
    """
    description = (
        "change-triage CLI 机器写入 triage 记录"
        "（依赖/优先级/冲突/版本/执行副作用五步分析）")
    if demand_zh:
        description += "〔{0}〕".format(demand_zh)
    cells = [
        "TRIAGE-{0}".format(task_id),
        task_id,
        "变更控制",
        description,
        "事实依据：change-triage 输出摘要（机器写入；命令输出 JSON 快照见 "
        "change-triage/{0}.json）".format(task_id),
        record_name,
        "change-triage",
        date_str,
        "G11",
        "TRIAGED",
    ]
    return "| " + " | ".join(cells) + " |\n", cells


def _intake_demand_source(task_id, priority, demand_source, demand_basis):
    """FIX-417 (moved verbatim from run_triage): the demand_source intake —
    FEAT-077 / ADR-021 §2.2.1, fail-closed.

    窗口协议（Coordinator R0 P1-2 裁定）：参数缺省/空 → 保守默认
    machine-signal（排序 rank 最末，绝不授予未挣得的 tie-break 优先）；
    显式提供非法值 → fail-closed 零写入。FEAT-080 (B3) 已将 CLI 旗标
    required=True 接线——CLI 路径不再可达本默认（DEC-290(5) 窗口关闭）。

    Returns (demand_source, demand_basis, error) — error is None on
    success, else a zero-write rejection message.
    """
    demand_source = str(demand_source or "").strip().lower()  # 大小写不敏感归一
    if not demand_source:
        demand_source = "machine-signal"  # 窗口协议保守默认（见上）
    demand_basis = str(demand_basis or "").strip()
    if demand_source not in DEMAND_SOURCES:
        return demand_source, demand_basis, (
            "demand_source must be one of user-named/"
            "active-defect/machine-signal (got {0!r}) — "
            "DEC-286(7)/DEC-287: 不标即违规（ADR-021 §2.2.1）"
            .format(demand_source))
    if demand_source == "user-named" and not demand_basis:
        return demand_source, demand_basis, (
            "demand_basis is required when demand_source="
            "user-named（防 BC-4 出身洗白——用户点名判定必须可"
            "追溯：用户原话/DEC 引用/活性缺陷证据锚；"
            "ADR-021 §2.2.1）")
    proposed = str(priority or "").strip().upper()
    if demand_source == "user-named" and proposed in ("P2", "P3"):
        # FEAT-077 规则（ADR-021 R0 返工版 §2.2.1 已正式收编该条款：
        # P2 化是倒挂以降级形态复活的路径）。拒绝而非静默升级：升级会篡改申报优先级，拒绝保持
        # 记录如实 + 调用方重新申报 ≥P1。
        return demand_source, demand_basis, (
            f"user-named 需求优先级强制 ≥P1（{proposed}+user-named 拒绝"
            f"——用户点名需求以 {proposed} 顺延即倒挂入口；请以 P0/P1 "
            "重新申报，FEAT-077 / DEC-286(7)）")
    return demand_source, demand_basis, None


TASK_ROW_REMEDY = (
    "任务表里还没有 {0} 的行。受理记录：{1}。建行提示：{2}")


def _task_row_hints(live_task_ids, task_id, record_path, record, plan_text) -> dict:
    """The two task-row output columns — ONE formula for both call paths.

    Design S8d / CR0-08: the accepted ticket's row may be missing; the
    hint is a success-output column (beside ``record_path``), never an
    error code. ``task_row_remedy`` appears ONLY when the row is missing.
    """
    missing = task_id not in live_task_ids
    hints = {"task_row_missing": missing}
    if missing:
        from task_row_mutations import creation_command

        command = creation_command(
            task_id, title=record.get("title"), priority=record.get("priority"),
            acceptance=record.get("acceptance"), version=record.get("target_version"),
            depends_on=record.get("depends_on") or (), plan_text=plan_text)
        hints["task_row_remedy"] = TASK_ROW_REMEDY.format(task_id, record_path, command)
    return hints


def _narrow_version_chain(version_chain, current, target, planned_next) -> list:
    """REL-108 S8d — the OUTPUT chain carries at most three roadmap rows.

    The roadmap can be long; the triage output only needs the decision
    context: the current version, the target version and the planned next
    one. Only rows that EXIST in the roadmap are kept — no synthesized row
    is invented for a version the roadmap does not carry (CR0-09). The
    record file keeps the full chain.
    """
    wanted = [v for v in (current, target, planned_next) if v]
    kept = [dict(row) for row in (version_chain or [])
            if row.get("version") in wanted]
    return kept[:3]


def _narrow_conflict_files(conflicts) -> list:
    """REL-108 S8d — the OUTPUT lists only the intersecting files.

    The record keeps each in-flight task's complete file set; the operator
    only needs the files that collide with the new ticket.
    """
    narrowed = []
    for entry in conflicts or []:
        item = dict(entry)
        item["files"] = list(entry.get("overlap") or [])
        narrowed.append(item)
    return narrowed


def _build_triage_record(task_id, title, priority_context, version_result,
                         depends_on, files, reason, demand_source,
                         demand_basis, dependency, conflicts, side_effect,
                         prior_art_entries, prior_art_required, acceptance=""):
    """FIX-417 (moved verbatim from run_triage): assemble the immutable
    machine record (TRIAGE_SCHEMA_VERSION 1 — additive keys only).

    任务身份属性与 title/priority 同级（ADR-021 §2.2.1：身份不进
    analysis）。additive——TRIAGE_SCHEMA_VERSION 保持 1（FIX-271 先例）。
    修订通道（ADR-021 §2.2.1 F-P1-3，R1 处置 a）：本键的生命周期修订经
    append_demand_revision 的 append-only 事件流管理——record 本体不可变。
    """
    today = date.today().isoformat()
    record = {
        "schema_version": TRIAGE_SCHEMA_VERSION,
        "task_id": task_id,
        "title": str(title or ""),
        "priority": priority_context["proposed"],
        "target_version": version_result["target"],
        "depends_on": depends_on,
        "files": [str(f) for f in files],
        "reason": str(reason or ""),
        "created_at": today,
        "tool": "change-triage",
        "tool_version": __version__,
        "analysis": {
            "dependency": {
                "unblocked": dependency["unblocked"],
                "blocked": dependency["blocked"],
                "blocked_by": dependency["blocked_by"],
                "unknown_deps": dependency["unknown_deps"],
                "archive_resolved_deps": dependency["archive_resolved_deps"],
                "unregistered_prefix_deps": dependency["unregistered_prefix_deps"],
                "cross_entity_refs": dependency["cross_entity_refs"],
                "status_contradictions": dependency["status_contradictions"],
                "cycles": dependency["cycles"],
                "cycle_warning": dependency["cycle_warning"],
                "new_task_cycle": dependency["new_task_cycle"],
            },
            "priority_context": {
                "proposed": priority_context["proposed"],
                "in_flight": priority_context["in_flight"],
                "version_chain": priority_context["version_chain"],
                # FEAT-077 / ADR-021 §2.2.1 — step-b 优先级判定上下文携带
                # demand_source（analysis 面回显；身份面顶层键见下）。
                "demand_source": demand_source,
                "demand_basis": demand_basis,
            },
            "conflicts": conflicts,
            "version": {
                "target": version_result["target"],
                "current": version_result["current"],
                "planned_next": version_result["planned_next"],
                "issues": version_result["issues"],
            },
            "side_effect": side_effect,
        },
        "snapshot": dependency["snapshot"],
    }
    if dependency.get("dependency_entry_hints"):
        record["analysis"]["dependency"]["dependency_entry_hints"] = dependency["dependency_entry_hints"]
    record["demand_source"] = demand_source
    record["demand_basis"] = demand_basis
    if isinstance(acceptance, str) and acceptance.strip():
        record["acceptance"] = acceptance
    # FEAT-111 / DEC-377④ — prior-art external-input face（additive，schema
    # 保持 1——FIX-271 先例）：设计/研究类 required=true 且 entries 非空占位；
    # 执行/修复类 required=false 披露豁免（entries 可自愿携带）。
    record["prior_art"] = list(prior_art_entries)
    record["prior_art_required"] = bool(prior_art_required)
    return record


def _write_triage_record(record, records_dir, record_name, evidence_path, evidence_row):
    """FIX-417 (moved verbatim from run_triage): machine-write the record
    + evidence row.

    P2-2: a failed evidence append rolls the record back so the two writes
    stay all-or-nothing (best-effort — true atomicity across two files is
    not achievable without a journal; the residual risk is documented in
    the module contract).

    Returns None on success, else an error message.
    """
    try:
        with (records_dir / record_name).open("x", encoding="utf-8") as target:
            created = os.fstat(target.fileno())
            target.write(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    except OSError as exc:
        return "cannot write triage record: {0}".format(exc)
    opened = False
    try:
        with evidence_path.open("a", encoding="utf-8") as fh:
            opened = True
            fh.write("\n" + evidence_row)
    except OSError as exc:
        # Once append began, its bytes may already be durable. Preserve ownership for recovery.
        if not opened:
            try:
                actual = records_dir / record_name
                if os.path.samestat(created, actual.lstat()):
                    actual.unlink()
            except OSError:
                pass
        return "cannot append evidence row: {0}".format(exc)
    return None


def _archive_evidence_has_task(volume, task_id, *, skip_own_intake=False):
    from archive_parsing import _EVD_ID_SHAPE_RE, _ROW_FAMILY_LINE_PREFIXES, _parse_family_row
    from governance_archive_data import expand_task_ids

    prefixes = tuple(_ROW_FAMILY_LINE_PREFIXES.values())
    with volume.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line.startswith(prefixes):
                continue
            parts = line.split("|", 3)
            if len(parts) < 3:
                continue
            row_id, owners = parts[1].strip(), parts[2].strip()
            if skip_own_intake and row_id == "TRIAGE-" + task_id:
                continue
            family = row_id.partition("-")[0]
            if family == "EVD":
                if not _EVD_ID_SHAPE_RE.fullmatch(row_id):
                    continue
            else:
                parsed = _parse_family_row(family, line)
                if not parsed:
                    continue
                if task_id in parsed[1]:
                    return True
            if task_id == owners or task_id in expand_task_ids(owners):
                return True
    return False


def archived_task_origin(governance_dir, task_id: str, *, skip_own_intake=False) -> str | None:
    """Look up ownership in standard task/evidence volumes, including unindexed ones."""
    if not _TASK_ID_RE.fullmatch(task_id):
        return None
    from archive_indexing import _extract_tasks_from_archive_file, evidence_archive_files
    from delivery_acceptance import _project_path, _regular_stat

    gov = Path(governance_dir)
    for family in ("tasks", "evidence"):
        try:
            directory = _project_path(gov.parent, f"{gov.name}/archive/{family}")
        except FileNotFoundError:
            continue
        for volume in evidence_archive_files(directory):
            _regular_stat(volume)
            if family == "tasks":
                found = any(owner == task_id for owner, _, _ in _extract_tasks_from_archive_file(volume))
            else:
                found = _archive_evidence_has_task(volume, task_id, skip_own_intake=skip_own_intake)
            if found:
                return volume.relative_to(gov.parent).as_posix()
    return None


def _planned_title_conflict(plan_tracker_text, task_id, title):
    """Return (existing_title, declared_title) when the task table already
    owns ``task_id`` with a different title (FIX-721)."""
    from plan_status import parse_task_table_rows

    try:
        rows = parse_task_table_rows(plan_tracker_text, plan_path=Path("plan-tracker.md"))
    except Exception:  # noqa: BLE001 — parse failure is handled by other readers
        return None
    declared = str(title or "").strip()
    for row in rows:
        if row.get("id") != task_id:
            continue
        existing = str(row.get("title") or "").strip()
        if existing and existing != declared:
            return existing, declared
    return None


def planned_task_matches(plan_tracker_text, task_id, title, acceptance) -> bool:
    """Recognize an already registered open task with the same declared scope."""
    from plan_status import (
        _W7_ACTIVE_MARKERS, _status_clean_cell, _status_col_name, _status_is_completed_cell,
        _status_table_stream,
    )

    matched = False
    for header, rows in _status_table_stream(plan_tracker_text):
        keys = [_status_col_name(cell) for cell in header]
        if "id" not in keys or "状态" not in keys:
            continue
        for cells in rows:
            row = dict(zip(keys, map(_status_clean_cell, cells)))
            if row.get("id") != task_id:
                continue
            status = row.get("状态", "")
            name = row.get("事项") or row.get("任务项") or row.get("任务名称")
            if (len(cells) != len(keys) or not name or name != title
                    or _status_is_completed_cell(status) or "已终止" in status or "已取消" in status
                    or not any(marker in status for marker in (*_W7_ACTIVE_MARKERS, "未开始", "已受理"))):
                return False
            if any(row[key] != acceptance for key in ("验收要求", "验收标准") if key in row):
                return False
            matched = True
    return matched


def run_triage(*, task_id: str, title: str = "", priority: str,
               target_version: str, depends_on, files, reason: str = "",
               acceptance: str = "", declared_side_effects: str = "",
               demand_source: str = "machine-signal", demand_basis: str = "",
               prior_art=None, plan_tracker_text: str, plan_path=None,
               current_version: str = "",
               governance_dir, existing_records=None, records_dir=None,
               evidence_path=None, native_intake=None, flow_units=None,
               dep_classification=None,
               _checked_native_intake=False) -> dict:
    """Run the mandatory five-step triage and write the machine record.

    Fail-closed: any step-ERROR (unknown dependency, invalid priority, empty
    files, stale target version, new-task cycle, malformed task id, invalid
    ``demand_source``, ``user-named`` without ``demand_basis``,
    ``user-named`` below the P1 floor) returns ``{"error": ...}`` and writes
    NOTHING — no record, no evidence row. Step-e (side-effect) issues are
    WARN (advisory): they land in the record and the summary but never
    block (WARN 起步，不得静默).

    demand_source intake (FEAT-077 / ADR-021 §2.2.1):

      - three-value closed enum ``user-named`` / ``active-defect`` /
        ``machine-signal``, normalized case-insensitively; an explicit
        non-enum value → ``{"error": ...}`` zero-write (the CLI thin entry
        maps it to exit 2);
      - ``user-named`` REQUIRES ``demand_basis`` (溯源依据：用户原话/DEC
        引用/活性缺陷证据锚 — 防 BC-4 出身洗白：user-named 判定必须可追溯);
      - ``user-named`` enforces a P1 priority floor (P2/P3+user-named →
        rejected, FEAT-077 task rule: 用户点名需求被 P2 顺延即倒挂入口 —
        NOTE: ADR-021 §2.2.1 carries no such clause; reported to the
        Coordinator as an ADR gap pending amendment);
      - **窗口协议（Coordinator R0 P1-2 裁定；窗口已随 FEAT-080/B3 关闭，
        DEC-290(5)）**: the parameter is OPTIONAL with the conservative
        default ``machine-signal`` — the historical B2→B3 window shape
        (the then-locked CLI call site could not pass the flag). FEAT-080
        wired ``--demand-source`` as required at the argparse layer, so
        the CLI path can no longer reach this default; it is retained for
        direct library callers only and still grants no unearned
        tie-break rank (machine-signal ranks last, ADR-021 §2.2.2 D1).

    Args:
        task_id: new task id (PREFIX-NNN).
        title: one-line task title.
        priority: proposed priority (P0/P1/P2/P3).
        target_version: target version (semver or unversioned marker).
        depends_on: the raw ``--depends-on`` declaration — a string, or a
            list or tuple of entries (joined with commas). Kept entries are
            the task IDs read from it by :func:`classify_dep_refs` (K2 rule
            one). This function does not refuse a kept entry for not being
            the ID of an existing flow unit: the entry goes to the dependency
            analysis like any task ID (blocked while in flight, refused as
            unknown when nothing proves it). On the CLI path
            ``cmd_change_triage`` has already refused every kept entry that
            is not the ID of an existing flow unit. Unless
            ``dep_classification`` is given, the kept dependencies and the
            two hint faces are all read here from it.
        files: product files the task will modify (MUST be non-empty for
            product-code tasks; quick-lane .governance/-only work does not
            use this command).
        reason: triage rationale (priority determination context).
        acceptance: acceptance-criteria text — step-e input for R5 wording
            detection (FIX-271 / AUDIT-146 §7.2 R2/R5).
        declared_side_effects: side-effect declaration (surface + blast
            radius) — satisfies the step-e declaration duty for
            outside-repo side effects (R2).
        demand_source: provenance of the demand (ADR-021 §2.2.1 three-value
            enum, case-insensitive; see the intake rules above).
        demand_basis: traceability basis for ``user-named`` (REQUIRED when
            demand_source=user-named).
        plan_tracker_text: raw plan-tracker markdown.
        current_version: the PROJECT's current version — the plan-tracker
            roadmap's highest released row
            (:func:`derive_project_current_version`; FIX-288 two-layer
            semantics — not the workflow/plugin version).
        governance_dir: ``.governance`` directory (records land under
            ``governance_dir/change-triage/``).
        existing_records: optional pre-loaded triage records (defaults to
            :func:`load_triage_records`).
        records_dir / evidence_path: explicit overrides for tests.
        flow_units: optional flow-unit records (dicts with ``task_id`` and
            ``runtime_status``). They are the unit face of the completion
            predicate (§K2 rule two b) — mapped to the task by ``task_id``.
        dep_classification: the :func:`classify_dep_refs` result computed by
            the caller (the CLI entry does this so the declaration's
            dependencies and the output hints share one reading). Omitted by
            direct library callers, who then get the same classification
            computed here.

    When ``dep_classification`` is given it is the only reading of the declaration: ``depends_on`` is not read, and the kept dependencies, the two hint faces and the record's dependency list all come from it. ``None`` (the default) keeps the library behavior — the classification is computed here from ``depends_on``.

    Returns:
        dict summary (record_path, evidence_row_written, analysis,
        snapshot_ref, wiring-free). ``task_row_missing`` is always present
        as a success-output column and ``task_row_remedy`` only when the
        row is missing (S8d / CR0-08). ``analysis.dependency`` additionally
        carries ``unregistered_prefix_deps`` / ``cross_entity_refs`` (hints,
        CR0-02) and ``status_contradictions`` (S8c). ``error`` key present
        on fail-closed input. Never raises.

    FIX-417: the intake validation, the record assembly, and the
    record+evidence write/rollback are extracted to _intake_demand_source /
    _build_triage_record / _write_triage_record; this function keeps the
    five-step analysis flow.
    """
    options = dict(
        task_id=task_id, title=title, priority=priority, target_version=target_version,
        depends_on=depends_on, files=files, reason=reason, acceptance=acceptance,
        declared_side_effects=declared_side_effects, demand_source=demand_source, demand_basis=demand_basis,
        prior_art=prior_art, plan_tracker_text=plan_tracker_text, plan_path=plan_path, current_version=current_version,
        governance_dir=governance_dir, existing_records=existing_records, records_dir=records_dir,
        evidence_path=evidence_path, native_intake=native_intake, flow_units=flow_units,
        dep_classification=dep_classification, _checked_native_intake=_checked_native_intake)

    def prepare(read_archive, archive_read_errors):
        if native_intake is not None:
            from loop_workflow import (_dependency_definition, _formal_start_options, _original_unit_intake,
                                       _payload, _prepare_start)
            state = _payload(runtime)
            units = state["flow_units"]
            native_options = _formal_start_options(task_id, native_intake)
            uid = native_options["unit_id"]
            original = next((u for u in units if u["flow_unit_id"].casefold() == uid.casefold()), {})
            root = runtime.parent.parent
            owner = _original_unit_intake(root, uid, task_id, {})
            if owner and owner["task_id"] != task_id:
                return refused(f"{uid} belongs to original intake {owner['task_id']}")

            known = {row.task_id for row in parse_task_dependencies(plan_tracker_text)}
            _, archive_completed = read_archive()
            classified = classify_dep_refs(depends_on, known | archive_completed,
                                           known, unit_ids=(u["flow_unit_id"] for u in units),
                                           native_task_ids=(u["task_id"] for u in units))
            if classified["deps"] != native_intake.get("dependencies", []):
                return refused(f"{uid}: native intake dependencies differ from depends_on")
            result = _dependency_definition(runtime.parent.parent, state, uid, classified["deps"], None, original, {})
            if "dependency_bindings" in result:
                classified["dependency_bindings"] = result["dependency_bindings"]
            options.update(flow_units=units, dep_classification=classified)
        prepared = _prepare_triage(**options, read_archive=read_archive, archive_read_errors=archive_read_errors)
        if not isinstance(prepared, dict):
            _require_intake_row(governance_dir, task_id, None)
            if native_intake:
                _prepare_start(root, state, prepared[0], **native_options)
            _validate_formal_intake_text(prepared[0])

        return prepared

    from loop_event_log import _cross_process_lock
    from loop_paro_engine import _commit_lock
    runtime = Path(governance_dir) / "flow-unit-runtime.json"
    try:
        prepared = prepare(*_intake_archive(governance_dir, plan_path))
        if isinstance(prepared, dict):
            return prepared
        with _cross_process_lock(runtime), _commit_lock(runtime):
            read_archive, archive_read_errors = _intake_archive(governance_dir, plan_path)
            prepared = prepare(read_archive, archive_read_errors)
            if isinstance(prepared, dict):
                return prepared
            result = _publish_triage(*prepared)
            return result if result.get("error") else _with_archive_read_errors(result, archive_read_errors)
    except (OSError, ValueError) as exc:
        if isinstance(exc, Refusal) and exc.code == "control_character":
            return refused_exc(exc)
        return refused(str(exc))


def _prepare_triage(*, task_id: str, title: str = "", priority: str,
               target_version: str, depends_on, files, reason: str = "",
               acceptance: str = "", declared_side_effects: str = "",
               demand_source: str = "machine-signal", demand_basis: str = "",
               prior_art=None, plan_tracker_text: str, plan_path=None,
               current_version: str = "",
               governance_dir, existing_records=None, records_dir=None,
               evidence_path=None, native_intake=None, flow_units=None,
               dep_classification=None, read_archive, archive_read_errors,
               _checked_native_intake=False):
    """Return either a refusal or the exact record and arguments for its single publication."""
    task_id = str(task_id or "").strip()
    if not _TASK_ID_RE.match(task_id):
        return refused("task_id must match PREFIX-NNN (e.g. FIX-241)")
    if not files:
        return refused("files is required and must be non-empty for a "
                         "product-code task (quick lane covers .governance/ "
                         "records only — FIX-228 boundary)")

    # ── prior-art intake gate (FEAT-111 / DEC-377④, fail-closed) ──
    prior_art_entries = normalize_prior_art_entries(prior_art)
    prior_art_required = task_id.split("-", 1)[0] in PRIOR_ART_REQUIRED_FAMILIES
    if prior_art_required:
        placeholders = [e for e in prior_art_entries
                        if is_prior_art_placeholder(e)]
        if not prior_art_entries or placeholders:
            return refused("prior-art external-input face is REQUIRED for "
                    "design/research family task {0} (PRIOR_ART_REQUIRED_"
                    "FAMILIES — DEC-377④ 终结自嗨)：entries MUST 引用先例/"
                    "竞品/外部证据（如 Rust RFC Prior art 节、专利审查 "
                    "prior-art 检索指南、竞品文档链接）；{1}——补齐 "
                    "--prior-art 后重试（fail-closed 零写入）".format(
                        task_id,
                        "占位/无效条目: {0}".format(
                            "; ".join(repr(e) for e in placeholders))
                        if placeholders else "当前无任何条目"))

    # ── demand_source intake (FEAT-077 / ADR-021 §2.2.1, fail-closed) ──
    demand_source, demand_basis, intake_error = _intake_demand_source(
        task_id, priority, demand_source, demand_basis)
    if intake_error is not None:
        return refused(intake_error)

    # FIX-249 P3-3/P3-4: resolve the record path up front and reject a
    # re-triage BEFORE the pure dependency/priority/version analysis. The
    # direct ``.exists()`` check is the authoritative "single record per
    # task" guard (module contract): unlike load_triage_records it also
    # catches malformed records (which Check 32 flags separately), so an
    # unparseable record file is never silently overwritten.
    if records_dir is None:
        records_dir = Path(governance_dir) / TRIAGE_SUBDIR
    records_dir = Path(records_dir)
    record_name = "{0}.json".format(task_id)
    if (records_dir / record_name).exists():
        return refused("task {0} already has a triage record — re-triage "
                         "is rejected (the machine record is immutable; use "
                         "a new task id or resolve manually)".format(task_id))

    if not _checked_native_intake:
        try:
            _require_intake_row(governance_dir, task_id, None)
            origin = archived_task_origin(governance_dir, task_id)
        except (OSError, ValueError) as exc:
            return refused(f"cannot verify archived ownership of {task_id}: {exc}")
        if origin and not planned_task_matches(plan_tracker_text, task_id, title, acceptance):
            return refused(f"{task_id} already belongs to archived work in {origin}. "
                             "Use an unused task ID or resume the original task.")

    conflict = _planned_title_conflict(plan_tracker_text, task_id, title)
    if conflict:
        existing_title, declared_title = conflict
        return refused(
            "task_id {0} 已被任务表里标题不同的行占用（该编号现属任务「{1}」，"
            "本次申报标题为「{2}」）——同号不同标题不能受理；请另取一个未占用的"
            "编号后重试".format(task_id, existing_title, declared_title),
            cause_key="task_id_title_conflict",
            remedy=(
                "核对任务表：{0} 现属「{1}」；给本事项另取编号（例如 {2}-<下一个"
                "未用序号>）后重新运行 change-triage（本次零写入）".format(
                    task_id, existing_title, task_id.split("-", 1)[0])),
            details={"task_id": task_id, "existing_title": existing_title,
                     "declared_title": declared_title})

    record_tasks = parse_task_dependencies(plan_tracker_text)
    live_task_ids = frozenset(t.task_id for t in record_tasks)
    archive_done, archive_completed = read_archive()
    # Classify the raw declaration once. The CLI passes the result of its
    # native unit check; a library caller can supply the units it observed.
    unit_status = {unit.get("flow_unit_id"): unit.get("runtime_status")
                   for unit in (flow_units or ())
                   if isinstance(unit, dict) and unit.get("flow_unit_id")}
    if dep_classification is None:
        dep_classification = classify_dep_refs(
            depends_on, live_task_ids | archive_completed,
            live_task_ids, unit_ids=unit_status)
    classified = dep_classification
    depends_on = list(classified["deps"])
    try:
        priority_context = analyze_priority_context(
            plan_tracker_text, priority)
    except ValueError as exc:
        return refused(str(exc))

    version_result = validate_version(
        target_version, current_version,
        version_chain=priority_context["version_chain"])
    if not version_result["ok"]:
        return refused("version adaptation failed: {0}".format(
            "; ".join(version_result["issues"])))

    # REL-108 §K2 rule two: ONE completion predicate (three branches) feeds
    # the dependency analysis AND the conflict check. FIX-341's archive-index
    # set is still injected for its dedicated ``archive_resolved_deps`` face;
    # the contradictions face tells both outputs WHY a task stays in flight.
    completion = completed_task_ids(plan_tracker_text, governance_dir, flow_units=flow_units,
                                    plan_path=plan_path, archive_completed_ids=archive_completed)
    contradicted_ids = status_contradictions(plan_tracker_text, governance_dir, plan_path=plan_path,
                                            archive_completed_ids=archive_completed)
    source_warnings = []
    records = existing_records
    if records is None:
        records = load_triage_records(governance_dir, warnings=source_warnings)
    records = [prepare_intake_report_record(record, source_warnings) for record in records]
    # A first native preview may validly return an empty unit list before the
    # project's runtime exists. The report still discloses this missing source.
    if native_intake and not flow_units:
        runtime = Path(governance_dir) / "flow-unit-runtime.json"
        if not runtime.is_file():
            try:
                with runtime.open("rb"):
                    pass  # Existence probe only; never replace the verified unit list.
            except OSError as exc:
                source_warnings.append(f"[WARN] flow-unit-runtime.json 依赖来源不可读：{exc}")
    report_tasks, _ = task_priority._resolve_row_demand_sources(
        record_tasks, governance_dir, records)
    dependency = run_dependency_analysis(
        plan_tracker_text, depends_on, task_id=task_id,
        report_tasks=report_tasks, records=records, flow_units=flow_units or (),
        source_warnings=source_warnings, archive_completed_ids=archive_done,
        proven_completed_ids=completion,
        unit_completed_ids=units_completed_task_ids(flow_units),
        unit_status=unit_status, exact_units=classified.get("exact_units", ()),
        dependency_bindings=classified.get("dependency_bindings", ()),
        intake_unit_id=native_intake["unit_id"] if _checked_native_intake and native_intake else None,
        contradicted_ids=contradicted_ids,
        unregistered_prefix_deps=classified["unregistered_prefix_deps"],
        cross_entity_refs=classified["cross_entity_refs"])
    dependency["dependency_entry_hints"] = classified.get("dependency_entry_hints", [])
    if dependency["unknown_deps"]:
        result = refused("dependency analysis failed — unknown task-family "
                         "dependency id(s): {0} (fail-closed, FIX-171 "
                         "conservative default)".format(
                             ", ".join(dependency["unknown_deps"])))
        return _with_archive_read_errors(result, archive_read_errors)
    if dependency["new_task_cycle"]:
        return refused("dependency analysis failed — new task {0} would "
                         "create a dependency cycle".format(task_id))

    conflicts = check_conflicts(
        files, records, completion,
        in_flight_notes=_in_flight_notes(plan_tracker_text, contradicted_ids))

    # Step e (FIX-271 / AUDIT-146 §7.2 R2): execution side-effect
    # declaration — purely additive analysis appended AFTER the four
    # legacy step keys (backward-compat hard constraint: the four-step
    # serialized prefix stays byte-identical).
    side_effect = analyze_side_effects(
        files, reason=reason, acceptance=acceptance,
        declared=declared_side_effects)

    record = _build_triage_record(
        task_id, title, priority_context, version_result, depends_on,
        files, reason, demand_source, demand_basis, dependency, conflicts,
        side_effect, prior_art_entries, prior_art_required, acceptance)

    # The exact rendered evidence row must be valid before either file is written.
    from governance_store import validate_machine_evidence_row

    evidence_row, cells = _evidence_row(
        task_id, record_name, record["created_at"],
        demand_zh=DEMAND_SOURCE_ZH.get(demand_source, ""))
    try:
        validate_machine_evidence_row(evidence_row, source_cells=cells)
    except Refusal as exc:
        return refused_exc(exc)

    # Machine-write the triage record and the checked evidence row.
    if evidence_path is None:
        evidence_path = Path(governance_dir) / "evidence-log.md"
    evidence_path = Path(evidence_path)
    if native_intake is not None:
        record["loop_intake"] = native_intake
        if "dependency_bindings" in classified:
            record["dependency_bindings"] = classified["dependency_bindings"]
    # REL-108 S8d — the record keeps the FULL data; the returned summary is
    # the distilled view (version chain ≤ 3, conflicts with intersecting
    # files only). The record path is in the summary for the full read.
    output_analysis = dict(record["analysis"])
    output_analysis["priority_context"] = dict(
        record["analysis"]["priority_context"])
    output_analysis["priority_context"]["version_chain"] = (
        _narrow_version_chain(
            record["analysis"]["priority_context"]["version_chain"],
            version_result["current"], version_result["target"],
            version_result["planned_next"]))
    output_analysis["conflicts"] = _narrow_conflict_files(conflicts)
    summary = {
        "task_id": task_id,
        "record_path": str(records_dir / record_name),
        "evidence_row_written": False,
        "record_id": "TRIAGE-{0}".format(task_id),
        "analysis": output_analysis,
        "snapshot": {
            "tool": dependency["snapshot"]["tool"],
            "module_version": dependency["snapshot"]["module_version"],
            "ref": "{0}/{1}".format(TRIAGE_SUBDIR, record_name),
        },
    }
    # REL-108 S8d — the accepted ticket may have no task-table row yet. A
    # success-output column, never an error: the triage is booked.
    summary.update(_task_row_hints(
        live_task_ids, task_id, summary["record_path"], record, plan_tracker_text))
    return record, records_dir, evidence_path, summary, evidence_row


def _validate_formal_intake_text(record):
    """Check the new intake record and any embedded unit declaration before publication."""
    from ledger_identifiers import control_character_refusal

    declaration = record.get("loop_intake", {})
    refusal = control_character_refusal(
        ("title", record["title"]), ("acceptance", record.get("acceptance")),
        ("loop_intake.goal", declaration.get("goal")), ("loop_intake.acceptance", declaration.get("acceptance")),
        ("loop_intake.authority", declaration.get("authority")),
        ("demand_basis", record.get("demand_basis")), ("prior_art", record.get("prior_art")))
    if refusal:
        raise refusal


def _same_intake_declaration(stored, declared):
    """FIX-679: replay compares the immutable declaration with authority normalized."""
    from loop_alignment import authority_value

    def normalized(value):
        if not isinstance(value, dict):
            return value
        return {**value, "authority": authority_value(value.get("authority"))}

    return normalized(stored) == normalized(declared)


def _publish_triage(record, records_dir, evidence_path, summary, evidence_row):
    try:
        records_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return refused("cannot create triage record dir: {0}".format(exc))
    write_error = _write_triage_record(record, records_dir, Path(summary["record_path"]).name,
                                       evidence_path, evidence_row)
    if write_error is not None:
        return refused(write_error)
    return {**summary, "evidence_row_written": True}


__all__ = [
    "TRIAGE_SUBDIR",
    "TRIAGE_SCHEMA_VERSION",
    "PRIORITIES",
    "LOCK_FILE_NAME",
    "DEFAULT_LOCK_TTL_SECONDS",
    "split_cli_items",
    "split_dep_ids",
    "classify_dep_refs",
    "run_dependency_analysis",
    "completed_task_ids",
    "units_completed_task_ids",
    "status_contradictions",
    "parse_version_chain",
    "derive_project_current_version",
    "analyze_priority_context",
    "validate_version",
    "check_conflicts",
    "analyze_side_effects",
    "load_triage_records",
    "load_demand_revisions",
    "append_demand_revision",
    "DEMAND_SOURCES",
    "DEMAND_SOURCE_ZH",
    "DEMAND_REVISION_SUFFIX",
    "BASIS_KINDS",
    "cross_check_triage_files",
    "acquire_dispatch_locks",
    "agent_locks_acquire_cli",
    "run_triage",
    "PRIOR_ART_REQUIRED_FAMILIES",
    "PRIOR_ART_NORMALIZATION_DATE",
    "is_prior_art_placeholder",
    "normalize_prior_art_entries",
]


def _dependency_without_unit(dependencies, flow_units, live_task_ids,
                             archive_completed_ids):
    """Identify a declaration without a native unit or a native owner."""
    existing = {value for unit in flow_units for value in (unit.get("flow_unit_id"), unit.get("task_id"))}
    for dependency in dependencies:
        if dependency in existing:
            continue
        if dependency in live_task_ids or dependency in archive_completed_ids:
            return refused(
                "依赖 {0} 是任务，但还没有流程单元".format(dependency),
                cause_key="dependency_without_unit",
                remedy=("先给它建流程单元：loop start --unit {0} --tier <tier> "
                        "--goal <goal> --acceptance <acceptance>（该任务已登记"
                        "验收时可省后两项；产品代码任务经 change-triage 受理也会"
                        "建）；已完成的依赖从 --depends-on 里去掉").format(
                            dependency),
                details={"dependency": dependency,
                         "dependency_kind": "task_without_unit"})
        return refused(
            "依赖 {0}：任务表与归档里都没有这个号".format(dependency),
            cause_key="dependency_without_unit",
            remedy=("核对依赖号，改正笔误；它确是任务，先给它建流程单元；"
                    "不是就从 --depends-on 里去掉"),
            details={"dependency": dependency,
                     "dependency_kind": "unknown_id"})
    return None


def _require_intake_row(governance_dir, task, record):
    """Require a stable count of all physical candidates before deciding ownership."""
    from archive_indexing import evidence_archive_files
    from delivery_acceptance import _project_path, _regular_stat
    from governance_readers import scan_ledger_row

    gov = Path(governance_dir)
    root = gov.parent
    record_id = "TRIAGE-" + task
    hot = gov / "evidence-log.md"
    archive = gov / "archive" / "evidence"

    def sample():
        files = []
        try:
            _regular_stat(_project_path(root, hot.relative_to(root).as_posix()))
        except FileNotFoundError:
            pass
        else:
            files.append(("hot", hot))
        try:
            archive_dir = _project_path(root, archive.relative_to(root).as_posix())
        except FileNotFoundError:
            pass
        else:
            files.extend(("cold", p) for p in evidence_archive_files(archive_dir))
        rows = []
        for source, path in files:
            try:
                _regular_stat(_project_path(root, path.relative_to(root).as_posix()))
                for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                    first = line.lstrip().split("|", 2)
                    if len(first) > 1 and first[0] == "" and first[1].strip() == record_id:
                        rows.append((source, path, number, line))
            except (ValueError, OSError) as exc:
                raise ValueError(f"cannot verify {record_id} in {path}: {exc}") from exc
        return files, rows

    previous = None
    for _ in range(3):
        try:
            current = sample()
        except ValueError:
            if _ == 2:
                raise
            previous = None
            continue
        if current == previous:
            break
        previous = current
    else:
        raise ValueError(f"{record_id}: evidence changed during verification of {hot} and {archive}")
    _, rows = current
    locations = ", ".join(f"{source} {path.as_posix()}:{n}" for source, path, n, line in rows)
    if record is None:
        if rows:
            raise ValueError(f"{record_id}: missing original {gov / TRIAGE_SUBDIR / (task + '.json')}; preserve {locations}")
        return None
    if len(rows) != 1:
        raise ValueError(f"{record_id} requires its unique original evidence row; found {len(rows)}: {locations}")
    _, cells = _evidence_row(task, f"{task}.json", record.get("created_at", ""),
                              DEMAND_SOURCE_ZH.get(record.get("demand_source"), ""))
    scan = scan_ledger_row(rows[0][3])
    if scan.code_span_cells != cells or scan.readback_cells != cells:
        raise ValueError(f"{record_id} evidence at {locations} does not match the original intake record")
    return rows[0][0]


def _write_exclusive_file(path: Path, data: bytes):
    """Create ``path`` with exact ``data`` bytes, refusing to overwrite."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if path.read_bytes() != data:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise OSError("archived copy verification failed: {0}".format(path))


def _event_log_other_units(path: Path, removed_ids):
    """Return unit ids other than ``removed_ids`` in an event log (fail-closed)."""
    other = set()
    for index, raw in enumerate(path.read_bytes().splitlines(), 1):
        if not raw.strip():
            continue
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("cannot parse {0} line {1}: {2}".format(path, index, exc)) from exc
        if not isinstance(event, dict):
            raise ValueError("{0} line {1} is not an object".format(path, index))
        unit = event.get("unit_id")
        if isinstance(unit, str) and unit and unit not in removed_ids:
            other.add(unit)
    return other


def withdraw_triage(*, task_id: str, reason: str = "", actor: str = "change-triage",
                    governance_dir, records_dir=None, runtime_path=None,
                    archive_dir=None, now=None) -> dict:
    """Withdraw an already-written triage record (FIX-721).

    The immutable original record is moved unchanged out of the active
    ``change-triage/`` directory into event material, an append-only
    withdrawal event row is written, and the loop unit created by that intake
    is removed from ``flow-unit-runtime.json``.  Evidence-log rows, task rows
    and the loop event log are preserved untouched.

    Returns a summary dict, or a refusal envelope (``{"error": ...}``) with
    zero writes on validation failure.  Never raises.
    """
    task_id = str(task_id or "").strip()
    if not _TASK_ID_RE.fullmatch(task_id):
        return refused("task_id must match PREFIX-NNN (e.g. FIX-241)")
    from ledger_identifiers import control_character_refusal

    raw_reason, raw_actor = str(reason or ""), str(actor or "")
    refusal = control_character_refusal(("--reason", raw_reason), ("--actor", raw_actor))
    if refusal:
        return refusal.envelope()
    reason = raw_reason.strip() or "operator withdrawal"
    actor = raw_actor.strip() or "change-triage --withdraw"

    gov = Path(governance_dir)
    if records_dir is None:
        records_dir = gov / TRIAGE_SUBDIR
    records_dir = Path(records_dir)
    record_path = records_dir / "{0}.json".format(task_id)
    try:
        from delivery_acceptance import _regular_stat

        _regular_stat(record_path)
    except FileNotFoundError:
        return refused(
            "task {0} has no active triage record to withdraw".format(task_id),
            cause_key="withdrawal_without_intake",
            remedy=(
                "确认编号：只有仍在 change-triage/{0}.json 的受理记录才能撤回；"
                "已撤回或从未受理的编号无需撤回").format(task_id))
    except (OSError, ValueError) as exc:
        return refused("cannot read triage record {0}: {1}".format(record_path, exc))
    try:
        original_bytes = record_path.read_bytes()
        record = json.loads(original_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return refused("cannot parse triage record {0}: {1}".format(task_id, exc))
    if not isinstance(record, dict) or record.get("task_id") != task_id:
        return refused("triage record {0} does not belong to {1}".format(record_path, task_id))
    digest = hashlib.sha256(original_bytes).hexdigest()

    from checks.flow_unit_runtime_v2 import validate_native_loop_payload
    from loop_event_log import _cross_process_lock
    from loop_paro_engine import _atomic_replace_bytes, _commit_lock, _serialize
    from loop_workflow import _payload

    runtime = Path(runtime_path) if runtime_path is not None else gov / "flow-unit-runtime.json"
    archive_dir = (Path(archive_dir) if archive_dir is not None
                   else gov / "materials" / TRIAGE_WITHDRAWN_MATERIAL_SUBDIR)
    moment = now if now is not None else datetime.now()
    stamp = moment.strftime("%Y%m%dT%H%M%S%f")
    target = archive_dir / "{0}-{1}.json".format(task_id, stamp)
    suffix = 1
    while target.exists():
        suffix += 1
        target = archive_dir / "{0}-{1}-{2}.json".format(task_id, stamp, suffix)

    try:
        with _cross_process_lock(runtime), _commit_lock(runtime):
            if not record_path.is_file():
                return refused("triage record {0} disappeared during withdrawal".format(task_id))
            if record_path.read_bytes() != original_bytes:
                return refused("triage record {0} changed during withdrawal; retry".format(task_id))
            state = _payload(runtime)
            units = state["flow_units"]
            intake = record.get("loop_intake") if isinstance(record.get("loop_intake"), dict) else {}
            unit_id = str(intake.get("unit_id") or task_id)
            matching = []
            for unit in units:
                uid = unit.get("flow_unit_id")
                if not isinstance(uid, str) or uid.casefold() != unit_id.casefold():
                    continue
                if str(unit.get("task_id", "")).casefold() != task_id.casefold():
                    return refused(
                        "unit {0} belongs to task {1}, not {2}; resolve manually".format(
                            uid, unit.get("task_id"), task_id))
                matching.append(unit)
            removed_ids = [unit["flow_unit_id"] for unit in matching]
            remaining = [unit for unit in units if unit not in matching]
            runtime_action = None
            new_runtime_bytes = None
            if matching:
                removed_set = set(removed_ids)
                for unit in remaining:
                    refs = set(unit.get("dependencies") or ())
                    for key in ("parent_unit_id", "previous_unit_id",
                                "continues_contract", "continues_scope"):
                        value = unit.get(key)
                        if isinstance(value, str):
                            refs.add(value)
                    if refs & removed_set:
                        return refused(
                            "cannot remove unit {0} while {1} still references it".format(
                                removed_ids[0], unit.get("flow_unit_id")),
                            remedy="先处理引用该单元的工作单元（依赖/子单元/续接），再撤回")
                if remaining:
                    new_state = dict(state)
                    new_state["flow_units"] = remaining
                    issues = validate_native_loop_payload(new_state)
                    if issues:
                        return refused(
                            "cannot produce a valid runtime ledger after withdrawal: "
                            + "; ".join(issues))
                    runtime_action = "replace"
                    new_runtime_bytes = _serialize(new_state)
                else:
                    runtime_action = "delete"

            event_log_path = runtime.with_name("loop-event-log.jsonl")
            event_log_bytes = None
            delete_event_log = False
            if runtime_action == "delete" and event_log_path.is_file():
                others = _event_log_other_units(event_log_path, set(removed_ids))
                if others:
                    return refused(
                        "cannot remove the only unit {0} while the event log records "
                        "other units: {1}; resolve manually".format(
                            removed_ids[0], ", ".join(sorted(others))))
                event_log_bytes = event_log_path.read_bytes()
                delete_event_log = True

            events_path = records_dir / "{0}{1}".format(task_id, TRIAGE_WITHDRAWAL_SUFFIX)
            sequence = 1
            if events_path.is_file():
                for raw in events_path.read_text(encoding="utf-8").splitlines():
                    try:
                        existing = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(existing, dict) and existing.get("task_id") == task_id:
                        sequence += 1
            event_id = "CTW-{0}-{1:03d}".format(task_id, sequence)
            try:
                archived_ref = target.relative_to(gov.parent).as_posix()
            except ValueError:
                archived_ref = str(target)
            event = {
                "event_id": event_id,
                "kind": "triage_withdrawn",
                "task_id": task_id,
                "reason": reason,
                "actor": actor,
                "withdrawn_at": moment.replace(microsecond=0).isoformat(),
                "record_path": "{0}/{1}.json".format(TRIAGE_SUBDIR, task_id),
                "archived_record_path": archived_ref,
                "record_sha256": digest,
                "unit_id": unit_id,
                "removed_units": removed_ids,
                "evidence_preserved": True,
            }

            created_paths = []
            events_created = not events_path.exists()
            prior_event_size = 0 if events_created else events_path.stat().st_size
            old_runtime_bytes = runtime.read_bytes() if runtime.is_file() else None
            runtime_replaced = False
            runtime_deleted = False
            event_log_deleted = False
            try:
                _write_exclusive_file(target, original_bytes)
                created_paths.append(target)
                if runtime_action == "delete":
                    if old_runtime_bytes is not None:
                        runtime_archive = archive_dir / "{0}-{1}.flow-unit-runtime.json".format(
                            task_id, stamp)
                        _write_exclusive_file(runtime_archive, old_runtime_bytes)
                        created_paths.append(runtime_archive)
                    if event_log_bytes is not None:
                        log_archive = archive_dir / "{0}-{1}.loop-event-log.jsonl".format(
                            task_id, stamp)
                        _write_exclusive_file(log_archive, event_log_bytes)
                        created_paths.append(log_archive)
                with events_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                if runtime_action == "replace":
                    _atomic_replace_bytes(runtime, new_runtime_bytes)
                    runtime_replaced = True
                elif runtime_action == "delete":
                    if runtime.is_file():
                        runtime.unlink()
                        runtime_deleted = True
                    if delete_event_log:
                        event_log_path.unlink()
                        event_log_deleted = True
                record_path.unlink()
            except (OSError, ValueError) as exc:
                rollback_errors = []
                if runtime_replaced or runtime_deleted:
                    try:
                        _atomic_replace_bytes(runtime, old_runtime_bytes)
                    except (OSError, ValueError) as rollback:
                        rollback_errors.append(str(rollback))
                if event_log_deleted:
                    try:
                        _atomic_replace_bytes(event_log_path, event_log_bytes)
                    except (OSError, ValueError) as rollback:
                        rollback_errors.append(str(rollback))
                try:
                    if events_created:
                        if events_path.exists():
                            events_path.unlink()
                    elif events_path.exists():
                        with events_path.open("r+b") as stream:
                            stream.truncate(prior_event_size)
                except OSError as rollback:
                    rollback_errors.append(str(rollback))
                for path in created_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as rollback:
                        rollback_errors.append(str(rollback))
                message = "withdrawal failed: {0}".format(exc)
                if rollback_errors:
                    message += "; rollback incomplete: " + "; ".join(rollback_errors)
                return refused(
                    message,
                    remedy="核对变更后重试；若留下归档副本请先人工核对再处理")

            return {
                "withdrawn": True,
                "task_id": task_id,
                "reason": reason,
                "actor": actor,
                "record_path": str(record_path),
                "archived_record_path": str(target),
                "archived_record_ref": archived_ref,
                "record_sha256": digest,
                "withdrawal_event_id": event_id,
                "withdrawal_event_path": str(events_path),
                "unit_id": unit_id,
                "unit_removed": bool(removed_ids),
                "removed_units": removed_ids,
                "runtime_updated": runtime_action == "replace",
                "runtime_removed": runtime_deleted,
                "loop_event_log_preserved": not event_log_deleted,
                "evidence_preserved": True,
            }
    except (OSError, ValueError) as exc:
        return refused("withdrawal failed: {0}".format(exc))


def cmd_change_triage(args, *, host_root, governance_dir, plan_path, read_task_rows, check_write, output_json):
    """Thin entry — change-triage CLI (FIX-237.4 / ADR-017 §4.4).

    Runs the mandatory five-step change-control triage for a new
    product-code task (dependency analysis via task-priority-analysis with
    snapshot / priority determination / same-file conflict check / version
    adaptation / execution side-effect declaration — FIX-271 / AUDIT-146
    §7.2 R2) and machine-writes the triage record
    (``.governance/change-triage/{TASK_ID}.json`` + evidence row). All logic
    lives in infra/change_triage.py; this entry is argparse glue + I/O
    (RISK-039 thin-entry discipline). Exits non-zero (2) fail-closed on any
    step error — without a triage record the task MUST NOT be created.
    Step-e side-effect issues are WARN (advisory): they surface in the JSON
    output and the record but do not change the exit code (WARN 起步，
    不得静默).

    FIX-278 G3 (write guard): on the success path the written artifacts are
    re-validated at write time (``check_write`` — the
    evidence-log row column contract + record JSON); a guard failure exits 2
    so a structural breach cannot be introduced silently (AUDIT-148 §4.2
    Check-14 无写时检测 gap).

    FEAT-111 / DEC-377④ (prior-art intake gate): ``--prior-art`` carries
    the external-input face — design/research family tasks
    (FEAT/DESIGN/RESEARCH/AUDIT) without valid precedent/competitor/
    external-evidence entries are rejected fail-closed inside
    :func:`change_triage.run_triage` (exit 2, zero writes); execution/
    repair families are exempt with ``prior_art_required=false`` on the
    record.

    FIX-288 ⑨ (version fact source): ``current_version`` is the PROJECT's
    current version — the highest 「已发布」 row of the HOST plan-tracker
    version roadmap (:func:`change_triage.derive_project_current_version`) —
    never the WORKFLOW version (the plugin SKILL.md frontmatter this entry
    read before FIX-288; that mismatch fail-closed-rejected legal target
    versions on older or roadmap-less hosts — router REL-002 after
    EVO-004/EV-038).

    A declaration first matches a complete native unit ID, otherwise a complete
    native task ID binds every current member. Replays retain the original
    membership. Unknown IDs and registered tasks without units are refused
    before publication. Dependency hints remain advisory.
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    from loop_workflow import (_check_archived_task, _dependency_definition, _original_unit_intake, _payload,
                               _prepare_start, _registration_locks_exist, _start_identity, _start_transaction,
                               _triage_intake, _validate_new_unit_text, runtime_path)
    from loop_alignment import authority_value

    root = Path(host_root)
    path = runtime_path(root)
    gov = Path(governance_dir)

    withdraw_flag = getattr(args, "withdraw", None)
    if withdraw_flag is not None:
        task_from_flag = withdraw_flag.strip() if isinstance(withdraw_flag, str) else ""
        task_from_task = str(getattr(args, "task", "") or "").strip()
        if task_from_task and task_from_flag and task_from_task != task_from_flag:
            result = refused(
                "--task and --withdraw name different tasks: {0} != {1}".format(
                    task_from_task, task_from_flag),
                remedy="只保留一个任务编号后重试 change-triage --withdraw <任务编号>")
        else:
            result = withdraw_triage(
                task_id=task_from_flag or task_from_task,
                reason=str(getattr(args, "reason", "") or ""),
                governance_dir=gov)
        if result.get("error"):
            output_json(result)
            sys.exit(2)
        output_json(result)
        return

    missing = [flag for flag, present in (
        ("--task", getattr(args, "task", None)),
        ("--priority", getattr(args, "priority", None)),
        ("--demand-source", getattr(args, "demand_source", None)),
        ("--files", getattr(args, "files", None)),
    ) if present is None]
    if missing:
        result = refused(
            "missing required argument(s): " + ", ".join(missing),
            remedy=("按 `cause` 补全必填参数后重试；撤回已写受理记录用 "
                    "`change-triage --withdraw <任务编号> --reason <原因>`"))
        output_json(result)
        sys.exit(2)
    args.task = str(args.task).strip()
    record_path = gov / TRIAGE_SUBDIR / (args.task + ".json")
    evidence_path = gov / "evidence-log.md"
    declared_side_effects = str(getattr(args, "side_effects", "") or "").strip()
    # FIX-679: --authority is optional; a blank/padded value records the exact
    # unspecified string, a padded name is stripped, so declaration, root
    # contract and loop start agree.
    authority = authority_value(str(getattr(args, "authority", "") or ""))

    def evaluate(state, commit=None):
        # Index rebuilds can finish between preflight and this transaction.
        read_archive, archive_read_errors = _intake_archive(gov, plan_path)
        plan = plan_path.read_text(encoding="utf-8") if plan_path.is_file() else ""
        title = args.title or next((r["title"] for r in read_task_rows(plan)
                                    if r["id"] == args.task and r.get("title")), "")
        live_ids = frozenset(task.task_id for task in parse_task_dependencies(plan))
        _, archived = read_archive()
        units = state["flow_units"]
        identity = _start_identity(args.task, None, getattr(args, "tier", "inner"), getattr(args, "gate", None))
        reread = _check_archived_task(root, path, args.task, args.task, shared=False, after=None,
                                      goal=title, acceptance=args.acceptance, state=state,
                                      defer_intake_error=commit is None)
        exists = os.path.lexists(record_path)
        if commit is None and (exists or reread) and _registration_locks_exist(path):
            # Another cooperating writer may be between its JSON and its evidence row.
            return None
        stored = _triage_intake(root, args.task) if exists else {}
        classified = classify_dep_refs(args.depends_on, live_ids | archived, live_ids,
                                       unit_ids=(unit["flow_unit_id"] for unit in units),
                                       native_task_ids=(unit["task_id"] for unit in units), previous_intake=stored)
        declaration = dict(unit_id=args.task, goal=title, acceptance=args.acceptance,
                           tier=getattr(args, "tier", "inner"), gate=getattr(args, "gate", None),
                           parent=getattr(args, "parent", None), authority=authority,
                           dependencies=list(classified["deps"]))
        options = {**declaration, **identity}
        owner = _original_unit_intake(root, args.task, args.task, stored)
        if owner and owner["task_id"] != args.task:
            raise ValueError(f"{args.task} belongs to original intake {owner['task_id']}")
        if exists:
            if not _same_intake_declaration(stored.get("loop_intake"), declaration):
                refusal = _dependency_without_unit(classified["deps"], units, live_ids, archived)
                if refusal is not None:
                    return _with_archive_read_errors(refusal, archive_read_errors)
            if (not _same_intake_declaration(stored.get("loop_intake"), declaration)
                    or stored.get("files") != split_cli_items(args.files)
                    or stored.get("priority") != args.priority or stored.get("demand_source") != args.demand_source
                    or stored.get("reason") != args.reason or stored.get("target_version") != args.version
                    or stored.get("demand_basis") != args.demand_basis
                    or stored.get("prior_art", []) != split_cli_items(args.prior_art)):
                raise ValueError("an immutable intake record already exists with different scope")
            unit, candidate = _prepare_start(root, state, stored, validate_new_text=False, **options)
            source = _require_intake_row(gov, args.task, stored)
            if source == "hot":
                issues = check_write(evidence_path, record_path, record_id="TRIAGE-" + args.task)
                if issues:
                    raise ValueError("; ".join(issues))
            if candidate is not None:
                # Recovery will create the missing unit. Match any declaration recorded by its writer.
                analysis = stored.get("analysis")
                effects = analysis.get("side_effect") if isinstance(analysis, dict) else None
                if isinstance(effects, dict) and "declared" in effects and effects["declared"] != declared_side_effects:
                    raise ValueError("the original intake has a different --side-effects declaration")
            _validate_new_unit_text(unit, candidate)
            if commit is None:
                return None
            commit(unit, candidate)
            hints = _task_row_hints(live_ids, args.task, str(record_path), stored, plan)
            if entry_hints := classified["dependency_entry_hints"]:
                hints["analysis"] = {"dependency": {"dependency_entry_hints": entry_hints}}
            return _with_archive_read_errors(
                {"record_path": str(record_path), "unit": unit["flow_unit_id"], "replayed": True, **hints},
                archive_read_errors)

        existing = next((u for u in units if u["flow_unit_id"].casefold() == args.task.casefold()), {})
        if not existing and args.task not in classified["deps"]:
            refusal = _dependency_without_unit(classified["deps"], units, live_ids, archived)
            if refusal is not None:
                return _with_archive_read_errors(refusal, archive_read_errors)
        resolved = _dependency_definition(root, state, args.task, classified["deps"], None, existing, {})
        if "dependency_bindings" in resolved:
            classified["dependency_bindings"] = resolved["dependency_bindings"]
        prepared = _prepare_triage(
            task_id=args.task, title=title, priority=args.priority,
            target_version=getattr(args, "version", "未规划版本") or "未规划版本",
            depends_on=args.depends_on, files=split_cli_items(args.files), reason=getattr(args, "reason", "") or "",
            acceptance=args.acceptance or "", declared_side_effects=declared_side_effects,
            demand_source=getattr(args, "demand_source", "") or "", demand_basis=getattr(args, "demand_basis", "") or "",
            prior_art=split_cli_items(getattr(args, "prior_art", None)), plan_tracker_text=plan, plan_path=plan_path,
            current_version=derive_project_current_version(plan), governance_dir=gov, native_intake=declaration,
            flow_units=units, dep_classification=classified,
            read_archive=read_archive, archive_read_errors=archive_read_errors,
            _checked_native_intake=not any(u["flow_unit_id"] == args.task and u["runtime_status"] == "completed"
                                           for u in units))
        if isinstance(prepared, dict):
            if commit is None and os.path.lexists(record_path):
                return None
            # Preserve start's earlier invalid parent/gate/acceptance diagnostic.
            _prepare_start(root, state, {}, validate_new_text=False, **options)
            return with_command_remedy("change-triage", prepared)
        record = prepared[0]
        # The original evidence-row ownership refusal keeps its precedence.
        unit, candidate = _prepare_start(root, state, record, validate_new_text=False, **options)
        try:
            _require_intake_row(gov, args.task, None)
        except ValueError:
            if commit is None and os.path.lexists(record_path):
                return None
            raise
        _validate_new_unit_text(unit, candidate)
        _validate_formal_intake_text(record)
        if commit is None:
            return None
        summary = _publish_triage(*prepared)
        if summary.get("error"):
            return with_command_remedy("change-triage", summary)
        issues = check_write(evidence_path, record_path, record_id=summary["record_id"])
        if issues:
            return {**summary, **refused(
                "change-triage write guard: " + "; ".join(issues),
                remedy=(
                    "修复写入产物（证据行/记录 JSON）后重新入账；记录已存在时"
                    "先人工处置 (change-triage/{0}.json + TRIAGE-{0} evidence "
                    "row) 再重试；列数标准来源=evidence-log 行族首行（首个非本次"
                    "写入的 TRIAGE 行，无行族时 EVD fallback——DEC-168 行族权威），"
                    "历史异构库中该标准行可能为旧行（列数漂移）——写入行符合当前"
                    "格式时先核对标准行本身".format(args.task)), details={"guard_issues": issues})}
        try:
            commit(unit, candidate)
        except (OSError, ValueError) as exc:
            return {**summary, **refused_exc(exc, remedy=COMMAND_REMEDIES["change-triage"])}
        return _with_archive_read_errors({**summary, "unit": unit["flow_unit_id"]}, archive_read_errors)

    try:
        result = evaluate(_payload(path))
        if result is None:
            with _start_transaction(root) as (state, commit):
                result = evaluate(state, commit)
    except (ValueError, OSError) as exc:
        result = refused_exc(exc, remedy=COMMAND_REMEDIES["change-triage"])
    if result.get("error"):
        output_json(result)
        sys.exit(2)
    if result.get("replayed"):
        output_json(result)
    else:
        output_json(result, indent=2)


def cmd_demand_source_revise(args, *, governance_dir):
    """Thin entry — demand-source-revise CLI (FEAT-080 / ADR-021 §2.2.1).

    B3 regularization of the revision channel: the window-era Coordinator
    library-level API becomes a first-class CLI face. Appends ONE
    demand_source revision event (``change-triage/{TASK_ID}.demand-
    revisions.jsonl`` + machine evidence row); the immutable triage record
    is never touched. All validation lives in
    :func:`change_triage.append_demand_revision` (RISK-039 thin-entry
    discipline; fail-closed → exit 2, zero writes): malformed task / no
    triage record / non-enum ``to`` / empty basis / bad basis_kind.
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    summary = append_demand_revision(
        task_id=args.task,
        to=args.to,
        demand_basis=getattr(args, "basis", "") or "",
        basis_kind=getattr(args, "basis_kind", "session-record")
        or "session-record",
        revised_by=getattr(args, "authorized_by", "") or "",
        governance_dir=governance_dir,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary.get("error"):
        sys.exit(2)
