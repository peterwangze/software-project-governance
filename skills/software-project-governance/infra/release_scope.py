"""FIX-709 — release gate scope object (design 2.1-2.4).

A ``ReleaseScope`` carries the release's own task/unit sets so a
``check-governance --release-scope <version>`` run can narrow B-class checks
and zero C-class counts; the daily run has no scope and every method here is
then the identity path.  Classes live in ``release_gate_classes`` — this
module only queries them (never restates a class literal).

The scope is process-global for the ONE release-gate ``check-governance``
run: ``workflow_cli.main`` activates it right after argument parsing, and the
four ``health_*_sections`` modules pass their section totals through
``finalise(check_id, count)``.  The frozen full-check selector contract
(``full_check_sources``) only allows ``yield <health module>.section_*(...)``
in ``_full_check_results`` and a plain ``(args)`` signature, so the count
cannot be finalised at that yield without changing the contract module; the
section boundary is the single counting point that remains, and it keeps the
class decision in this one module.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import re

import release_gate_classes

#: Severities that block a release (design 4.1); everything else is advice.
_FAILING_SEVERITIES = frozenset({"FAIL", "BLOCKING", "ERROR", "FATAL"})

#: A task id in its bare form (``FIX-901``); unit ids may carry dots but task
#: ids do not, and a cell is only attributable when it is ONE such id.
_TASK_ID_CELL = re.compile(r"[A-Z]+-\d+")


def task_id_of_cell(cell):
    """The ONE task id a table cell names, or ``None`` (review R5 N-5).

    Attribution is written only when the cell is a single bare task id.
    Placeholders, ranges and multi-task cells stay unattributable, so their
    findings are disclosed instead of being pinned to whichever id happened to
    come first (and then silently dropped when that id is another release's).
    """
    text = str(cell or "").strip().strip("*`")
    return text if _TASK_ID_CELL.fullmatch(text) else None


def _keep_task_ids(scope, ids):
    return [tid for tid in ids or () if isinstance(tid, str) and scope.includes_task(tid)]


def _keep_task_dicts(scope, entries):
    return [entry for entry in entries or ()
            if isinstance(entry, dict) and entry.get("task_id")
            and scope.includes_task(str(entry["task_id"]))]


def _narrow_evidence_completeness(scope, result):
    return {**result,
            "missing_evidence": _keep_task_ids(scope, result.get("missing_evidence"))}


#: The two per-unit receipt shapes emitted by ``checks.loop_receipts``:
#: ``"{unit}: missing completion receipt"`` and
#: ``"{unit} {gate} #{attempt}: {detail}"``.  Anything else is not a per-unit
#: receipt at all (e.g. the global "runtime unreadable" exception string).
_RECEIPT_UNIT = re.compile(
    r"^(?P<unit>[^\s:]+)(?:: missing completion receipt\b|\s+[^\s#]+\s+#\d+:)")


def _narrow_gate_consistency(scope, result):
    """Filter the evidence arm; loop receipts keep only this release's units.

    ``receipt_issues`` has two attributable shapes (checked by
    ``_RECEIPT_UNIT``) — both start with the unit id.  An entry that does not
    match either shape is a global ledger failure (the runtime file could not
    be read): it is kept and marked no-conclusion instead of being silently
    dropped (review must-fix 1 / design 3 row 3 / N-15).
    """
    narrowed = []
    for issue in result or ():
        kind = issue.get("type")
        if kind == "completed_tasks_missing_evidence":
            narrowed.append({**issue,
                             "detail": _keep_task_ids(scope, issue.get("detail"))})
        elif kind == "loop_receipt":
            detail = str(issue.get("detail", "")).strip()
            match = _RECEIPT_UNIT.match(detail)
            if match is None:
                narrowed.append({**issue, "no_conclusion": True})
            elif match.group("unit") in scope.unit_ids:
                narrowed.append(issue)
        else:
            narrowed.append(issue)
    return narrowed


def _narrow_evidence_quality(scope, result):
    """Attributed findings shrink; unattributable ones are disclosed, not counted."""
    task_by_evidence = result.get("task_by_evidence") or {}
    narrowed = dict(result)
    unattributed = []
    for key in ("session_context", "circular_refs", "empty_output"):
        kept = []
        for finding in result.get(key) or ():
            evd_id = str(finding).split(" ", 1)[0]
            task_id = task_by_evidence.get(evd_id)
            if not task_id:
                unattributed.append(finding)
            elif scope.includes_task(str(task_id)):
                kept.append(finding)
        narrowed[key] = kept
    narrowed["unattributed"] = unattributed
    return narrowed


def _narrow_protocol_compliance(scope, result):
    narrowed = dict(result)
    narrowed["dri_violations"] = _keep_task_dicts(scope, result.get("dri_violations"))
    tasks = result.get("evidence_format_tasks") or []
    kept_entries, kept_tasks, unattributed = [], [], []
    for entry, task_id in zip(result.get("evidence_format") or (), tasks):
        if not task_id:
            unattributed.append(entry)
        elif scope.includes_task(str(task_id)):
            kept_entries.append(entry)
            kept_tasks.append(task_id)
    narrowed["evidence_format"] = kept_entries
    narrowed["evidence_format_tasks"] = kept_tasks
    narrowed["unattributed"] = unattributed
    return narrowed


def _narrow_sequential_ids(scope, result):
    return {**result,
            "completed_missing_evidence": _keep_task_ids(
                scope, result.get("completed_missing_evidence"))}


def _narrow_structural_validity(scope, result):
    """Row-level findings shrink to this release; file/header findings stay."""
    kept = []
    for issue in result or ():
        task_id = issue.get("task_id")
        if not task_id or scope.includes_task(str(task_id)):
            kept.append(issue)
    return kept


def _narrow_goal_alignment(scope, result):
    return {**result, "entries": _keep_task_dicts(scope, result.get("entries"))}


def _narrow_user_impact(scope, result):
    return {**result, "entries": _keep_task_dicts(scope, result.get("entries"))}


def _narrow_declared_contracts(scope, result):
    narrowed = {**result,
                "required_tasks": _keep_task_ids(scope, result.get("required_tasks")),
                "entries": _keep_task_dicts(scope, result.get("entries"))}
    # Package-level issues carry no task and point at in-package templates.
    return narrowed


def _narrow_interruption_policy(scope, result):
    return {**result,
            "required_tasks": _keep_task_ids(scope, result.get("required_tasks")),
            "entries": _keep_task_dicts(scope, result.get("entries"))}


def _narrow_team_review(scope, result):
    tasks = _keep_task_ids(scope, result.get("review_gap_tasks"))
    return {**result, "review_gap_tasks": tasks, "unreviewed": len(tasks)}


def _narrow_agent_activation(scope, result):
    tasks = _keep_task_ids(scope, result.get("bypassed_tasks"))
    return {**result, "bypassed_tasks": tasks, "analyst_bypassed": len(tasks)}


def _narrow_review_debt(scope, result):
    debt = _keep_task_ids(scope, result.get("review_debt_tasks"))
    fuse = _keep_task_ids(scope, result.get("degraded_fuse_tasks"))
    return {**result, "review_debt_tasks": debt, "review_debt_count": len(debt),
            "degraded_fuse_tasks": fuse}


def _narrow_review_coverage(scope, result):
    tasks = _keep_task_ids(scope, result.get("unreviewed_tasks"))
    return {**result, "unreviewed_tasks": tasks, "unreviewed": len(tasks)}


def _narrow_untracked(scope, result):
    """Entry-surface files are release content already; the section owns the count."""
    return result


def _narrow_review_provenance(scope, result):
    def keep(items):
        return [item for item in items or ()
                if not item.get("task_id") or scope.includes_task(str(item["task_id"]))]
    return {**result, "violations": keep(result.get("violations")),
            "warnings": keep(result.get("warnings"))}


def _narrow_citation_origin(scope, result):
    """FEAT-152 / D6: Check 44 is class B — keep this release's rows only.

    Findings carry the ledger row's ``task_id``; rows without one (or belonging
    to the release's tasks) stay. The violation count is recomputed from the
    filtered FAIL-window findings so the narrowed ``issue_count`` is the number
    the section totals.
    """
    def keep(window):
        return [item for item in result.get("findings") or ()
                if item.get("window", "fail") == window
                and (not item.get("task_id") or scope.includes_task(str(item["task_id"])))]
    violations, warnings = keep("fail"), keep("warn")
    stats = {**(result.get("stats") or {}), "violations": len(violations), "warnings": len(warnings),
             "findings_total": len(violations) + len(warnings)}
    return {**result, "findings": violations + warnings, "stats": stats,
            "issue_count": len(violations)}


def _narrow_external_body(scope, result):
    """FEAT-148 / D11a: Check 45 is class B — keep this release's rows only.

    Narrowing runs on the FULL findings list returned by the check (display
    truncation is a rendering concern only), so a violation beyond the first
    display page can never be dropped and a release gate cannot false-PASS.
    Findings carry the ledger row's ``task_id``; rows without one (or
    belonging to the release's tasks) stay.  The violation count and the
    visible status counters are recomputed from the filtered findings.
    """
    findings = result.get("findings") or ()
    keep = [item for item in findings
            if not item.get("task_id")
            or scope.includes_task(str(item["task_id"]))]
    violations = [item for item in keep if item.get("window", "fail") == "fail"]
    historical = [item for item in keep
                  if item.get("window", "fail") != "fail"]
    stats = {**(result.get("stats") or {})}
    limit = int(result.get("display_limit") or 8)
    stats["findings_total"] = len(keep)
    stats["findings_omitted"] = max(0, len(keep) - limit)
    for status_key in ("missing", "fingerprint_mismatch", "invalid"):
        stats[status_key] = sum(
            1 for item in keep if item.get("status") == status_key)
    return {**result, "findings": violations + historical, "stats": stats,
            "issue_count": len(violations)}


def _narrow_change_triage(scope, result):
    """Keep this release's missing-record tasks; rewrite the aggregate line.

    The aggregate issue string lists every task without a triage record; its
    first task id may belong to another release, so the line is rebuilt from
    the FILTERED ``tasks_without_record`` (review must-fix 2).  Record-validity
    and wiring issues keep their existing, task-token-filtered handling.
    """
    tasks = _keep_task_ids(scope, result.get("tasks_without_record"))
    issues = []
    marker = "no triage record: "
    for issue in result.get("issues") or ():
        text = str(issue)
        if marker in text:
            if tasks:
                start = text.index(marker) + len(marker)
                end = text.find(" (MUST", start)
                tail = text[end:] if end >= 0 else ""
                issues.append(text[:start] + ", ".join(sorted(tasks)) + tail)
            continue
        token = re.search(r"[A-Z]+-\d+", text)
        if "change-triage CLI wiring" in text or not token:
            issues.append(issue)      # wiring / record-level finding: keep
        elif scope.includes_task(token.group(0)):
            issues.append(issue)
    return {**result, "tasks_without_record": tasks, "issues": issues}


def _narrow_completion_recommendation(scope, result):
    def keep(items):
        return [item for item in items or ()
                if not item.get("task_id") or scope.includes_task(str(item["task_id"]))]
    return {**result, "violations": keep(result.get("violations")),
            "warnings": keep(result.get("warnings"))}


def _narrow_risk_mitigation(scope, result):
    """Keep risks whose mitigation task refs land inside this release (design 3/36)."""
    violations, warnings, unattributed, no_conclusion = [], [], [], []
    for item in result.get("violations") or ():
        refs = [ref for ref in item.get("task_refs") or ()
                if scope.includes_task(str(ref))]
        if item.get("task_refs") and refs:
            violations.append(item)
        elif not item.get("task_refs"):
            unattributed.append(item)
    for item in result.get("warnings") or ():
        reason = str(item.get("reason", ""))
        if item.get("rule") == "R1" and "task_status_map 无法验证" in reason:
            # Design 3/36: an unreadable status map is "no conclusion", never
            # a silent WARN under the release gate.
            no_conclusion.append(item)
            continue
        refs = [ref for ref in item.get("task_refs") or ()
                if scope.includes_task(str(ref))]
        if item.get("task_refs") and refs:
            warnings.append(item)
        elif not item.get("task_refs"):
            unattributed.append(item)
    return {**result, "violations": violations, "warnings": warnings,
            "unattributed": unattributed, "no_conclusion": no_conclusion}


#: Per-check B-class narrowing adapters.  One implementation per check id;
#: sections only call ``release_scope.narrow`` (never their own copy).
_NARROWERS = {
    "1": _narrow_evidence_completeness,
    "3": _narrow_gate_consistency,
    "4": _narrow_evidence_quality,
    "5": _narrow_protocol_compliance,
    "13": _narrow_sequential_ids,
    "14": _narrow_structural_validity,
    "16": _narrow_goal_alignment,
    "17": _narrow_user_impact,
    "18c": _narrow_declared_contracts,
    "18d": _narrow_declared_contracts,
    "18e": _narrow_declared_contracts,
    "18f": _narrow_declared_contracts,
    "18g": _narrow_declared_contracts,
    "18i": _narrow_interruption_policy,
    "19": _narrow_team_review,
    "20": _narrow_agent_activation,
    "21": _narrow_review_debt,
    "22": _narrow_review_coverage,
    "25": _narrow_untracked,
    "30c": _narrow_review_provenance,
    "32": _narrow_change_triage,
    "34": _narrow_completion_recommendation,
    "36": _narrow_risk_mitigation,
    "44": _narrow_citation_origin,  # FEAT-152 / D6: WARN → FAIL, class B
    "45": _narrow_external_body,    # FEAT-148 / D11a: external body FAIL, class B
}

#: The scope of the current release-gate run (None on the daily path).
_ACTIVE_SCOPE: ContextVar = ContextVar("spg_release_scope", default=None)


@dataclass(frozen=True)
class ReleaseScope:
    """The release's own task and work-unit sets plus where they came from."""

    version: str
    task_ids: frozenset = field(default_factory=frozenset)
    unit_ids: frozenset = field(default_factory=frozenset)
    source: dict = field(default_factory=dict)

    def finalise(self, check_id, count):
        """Class C never counts; A and B keep their totals (design 2.1)."""
        if release_gate_classes.class_of_check(check_id) == "C":
            return 0
        return count

    def fail_only(self, check_id, severity, n):
        """Class B counts failure-level severity only; other classes pass through."""
        if release_gate_classes.class_of_check(check_id) == "B":
            return n if str(severity).upper() in _FAILING_SEVERITIES else 0
        return n

    def narrow(self, check_id, result):
        """Narrow one B-class check result to this scope's tasks.

        The adapter table is keyed by check id and implemented once in this
        module (G2); a caller reaching here for an id without an adapter is a
        wiring bug, so the assertion fires instead of silently passing the
        unfiltered result through.
        """
        assert check_id in _NARROWERS, (
            f"release scope has no narrowing adapter for check {check_id}")
        return _NARROWERS[check_id](self, result)

    def includes_task(self, task_id):
        """Whether ``task_id`` is inside this scope (all-tasks fallback included)."""
        if self.source.get("task_scope") == "all_tasks":
            return True
        return task_id in self.task_ids

    def preconditions(self):
        """Explicit no-conclusion findings for unreadable OR empty scope sets.

        Review R5 N-4: every no-conclusion rendering carries the same machine
        marker (``no_conclusion``) and names the actual cause plus the way
        out; none borrows the execution gates' environment sentence.
        """
        findings = [
            f"no_conclusion — 本版任务集不可读（账本读不了），重跑或先修账本：{reason}"
            for reason in self.source.get("unreadable", ())
        ]
        findings.extend(
            f"no_conclusion — 本版任务集为空，重跑或先修账本：{reason}"
            for reason in self.source.get("empty", ())
        )
        findings.extend(
            f"no_conclusion — 本版发布单元集为空，重跑或先修运行台账：{reason}"
            for reason in self.source.get("empty_units", ())
        )
        return findings


def from_args(args):
    """Build the gate scope from the internal ``--release-scope`` option.

    ``None`` (or an empty value) means the daily path: no narrowing, no
    class-C zeroing.
    """
    version = getattr(args, "release_scope", None)
    if not version:
        return None
    return build(str(version))


def build(version, *, governance_dir=None):
    """Read the release's task and unit sets; unreadable facts are explicit."""
    import workflow_project_roots as paths

    governance_dir = (Path(governance_dir) if governance_dir is not None
                      else paths.GOVERNANCE_DIR)
    source = {
        "release_version": version,
        "task_source": "task_table",
        "task_count": 0,
        "unit_count": 0,
        "unreadable": [],
        "empty": [],
        "empty_units": [],
    }
    task_ids = _task_ids_for_version(
        version, governance_dir / "plan-tracker.md", source)
    if source["unreadable"]:
        # Design 2.2 second source (not combined): a project whose configured
        # active version already equals the release makes every task in scope
        # (the strict direction), so the gate can still judge this release.
        active_version = _active_version()
        if active_version == version:
            source["task_source"] = "active_version"
            source["task_scope"] = "all_tasks"
            source["fallback_reason"] = list(source["unreadable"])
            source["unreadable"] = []
            task_ids = frozenset()
    elif not task_ids:
        # A readable table with zero matching rows is NOT a clean empty scope
        # (design 2.1 / analysis 4.2: never a silent empty set — the version
        # may be misspelled or the rows may only live in the headerless
        # recent-completion window that carries no version column).
        source["empty"].append(
            f"plan-tracker has no task row whose 目标版本 equals `{version}`")
    unit_ids = _unit_ids_for_version(version, governance_dir, source)
    if not unit_ids:
        # N-3: separate wording from the task-set empty case — the reader must
        # not have to parse the reason to know which set is empty.
        source["empty_units"].append(
            f"flow-unit-runtime has no G9 work unit bound to `{version}`")
    source["task_count"] = len(task_ids)
    source["unit_count"] = len(unit_ids)
    return ReleaseScope(version=version, task_ids=task_ids,
                        unit_ids=unit_ids, source=source)


def activate(scope):
    """Make ``scope`` the active release-gate scope (``None`` clears it)."""
    _ACTIVE_SCOPE.set(scope)
    return scope


def active():
    """The scope of the current run, or ``None`` on the daily path."""
    return _ACTIVE_SCOPE.get()


def active_task_ids():
    """The task filter for range-aware checks, or ``None`` (no narrowing)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None or scope.source.get("task_scope") == "all_tasks":
        return None
    return scope.task_ids


def narrow(check_id, result):
    """Section-boundary result narrowing (identity without an active scope)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return result
    return scope.narrow(check_id, result)


def fail_only(check_id, severity, n):
    """Counting-point severity filter (identity without an active scope)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return n
    return scope.fail_only(check_id, severity, n)


def preconditions():
    """Section-boundary preconditions (empty without an active scope)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return []
    return scope.preconditions()


def summary_line():
    """One-line disclosure of the active scope's source and set sizes (N-1).

    In the active-version fallback the task set is *all* tasks, so a count
    from the empty table would read as "nothing is judged" — the line names
    the range instead (review R5 note 1).
    """
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return ""
    units = scope.source.get("unit_count", 0)
    if scope.source.get("task_source") == "active_version":
        return (
            f"release scope {scope.version}: 任务集来源=活动版本（任务表不可读），"
            f"任务范围=全部任务，发布单元={units}")
    return (
        f"release scope {scope.version}: 任务集来源=任务表，"
        f"任务数={scope.source.get('task_count', 0)}，发布单元={units}")


def full_scope_marker():
    """``（全量）`` when a release scope is active, ``""`` on the daily path.

    FIX-709 (G4a; G2 review N-8): a section line that still reads the
    unfiltered totals must say so instead of implying the scoped set.
    """
    return "（全量）" if _ACTIVE_SCOPE.get() is not None else ""


def scope_units_view(view, version, *, governance_dir=None):
    """Limit a loop view's ``units`` to the release unit closure (design 6.6).

    Returns a NEW dict; the caller's view is never mutated.  ``scope_message``
    discloses ``scoped to release <version>``; units left out are added to
    ``omitted_units`` so the scoped view still distinguishes "nothing in
    this release" from "nothing recorded".  The closure is the same set the
    release gate uses (release unit + transitive dependencies + children).
    """
    scope = build(version, governance_dir=governance_dir)
    units = list(view.get("units") or ())
    keep = scope.unit_ids
    scoped = [unit for unit in units if unit.get("flow_unit_id") in keep]
    result = dict(view)
    result["units"] = scoped
    result["release_scope"] = version
    result["scope_message"] = f"scoped to release {version}"
    if len(scoped) != len(units):
        result["omitted_units"] = (
            (result.get("omitted_units") or 0) + len(units) - len(scoped))
    if not keep:
        reason = "; ".join(scope.preconditions()) or "no release work unit"
        result["scope_message"] = (
            f"scoped to release {version} — release unit closure is empty: "
            f"{reason}")
    return result


def finalise(check_id, count):
    """Section-boundary count finalisation (identity without an active scope)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return count
    return scope.finalise(check_id, count)


def _active_version():
    """The project-configured active version (resolve_entry.read_active_version).

    Reads ``PLUGIN_HOME/SKILL.md``'s version (resolve_entry.py:145-147): the
    installed skill's declared version, i.e. the version the candidate tree
    itself carries.
    """
    from resolve_entry import read_active_version
    return read_active_version()


def _task_ids_for_version(version, tracker_path, source):
    """Task ids whose ``目标版本`` cell is this release (design 2.2)."""
    from checks.provenance_domain import _parse_semver

    release_version = _parse_semver(version)
    if release_version is None:
        source["unreadable"].append(
            f"release version `{version}` is not a bare X.Y.Z")
        return frozenset()
    try:
        text = tracker_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        source["unreadable"].append(f"{tracker_path.name} is missing")
        return frozenset()
    except (OSError, UnicodeError) as exc:
        source["unreadable"].append(
            f"{tracker_path.name} is unreadable ({type(exc).__name__}: {exc})")
        return frozenset()

    from task_priority import _iter_task_table_rows_text, parse_task_dependencies

    headers = []
    list(_iter_task_table_rows_text(text, on_header=headers.append))
    tasks = parse_task_dependencies(text)
    if not headers:
        # FIX-480 fail-closed discipline: no recognized task-table header is
        # an unreadable ledger, never a silent zero-task scope.
        source["unreadable"].append(
            "plan-tracker has no recognized priority task-table header")
    elif not any("目标版本" in str(cell) for header in headers for cell in header):
        source["unreadable"].append(
            "plan-tracker task table has no 目标版本 column; "
            "the release task set cannot be derived")
    if not tasks:
        from checks.evidence_domain import _hot_task_shape_warnings

        warnings = _hot_task_shape_warnings(tracker_path)
        source["unreadable"].extend(
            warnings or ["plan-tracker task table has no parseable task rows"])
        return frozenset()

    return frozenset(
        task.task_id for task in tasks
        if _parse_semver(task.target_version) == release_version)


def _unit_ids_for_version(version, governance_dir, source):
    """Release work unit + dependency/child closure (design 2.2)."""
    from governance_readers import read_health_snapshot
    from loop_workflow import _payload

    try:
        state = read_health_snapshot(
            _payload, Path(governance_dir) / "flow-unit-runtime.json")
    except (ValueError, OSError, TypeError, KeyError) as exc:
        source["unreadable"].append(f"flow-unit-runtime is unreadable: {exc}")
        return frozenset()
    return _release_unit_ids(state.get("flow_units") or [], version)


def _release_unit_ids(units, version):
    """Transitive dependencies + children of the G9 units bound to ``version``.

    Mirrors ``loop_workflow.release_issues``' unit selection and the
    deps/children walk of ``_unfinished(..., children=True)``, without its
    receipt verification — this set only scopes checks, it never certifies.
    """
    if not version:
        return frozenset()
    children = {}
    for unit in units:
        children.setdefault(unit.get("parent_unit_id"), []).append(
            unit["flow_unit_id"])
    pending = [
        unit["flow_unit_id"] for unit in units
        if unit.get("gate_state", {}).get("gate_id") == "G9"
        and unit.get("release_version") == version
    ]
    seen = set()
    while pending:
        unit_id = pending.pop()
        if unit_id in seen:
            continue
        seen.add(unit_id)
        for unit in units:
            if unit["flow_unit_id"] == unit_id:
                pending.extend(unit.get("dependencies") or ())
                break
        pending.extend(children.get(unit_id, ()))
    return frozenset(seen)
