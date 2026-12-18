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

import release_gate_classes

#: Severities that block a release (design 4.1); everything else is advice.
_FAILING_SEVERITIES = frozenset({"FAIL", "BLOCKING", "ERROR", "FATAL"})

#: Per-check B-class narrowing adapters, filled by G2.  Until then an
#: adapter-less B id asserts in ``narrow`` — a section must never silently
#: look filtered when it is not.
_NARROWERS: dict = {}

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

    def preconditions(self):
        """Explicit findings when the task/unit sets could not be read (2.4)."""
        return [
            f"本版任务集不可读——按没有结论处理，重跑或先修账本：{reason}"
            for reason in self.source.get("unreadable", ())
        ]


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
    }
    task_ids = _task_ids_for_version(
        version, governance_dir / "plan-tracker.md", source)
    unit_ids = _unit_ids_for_version(version, governance_dir, source)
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


def finalise(check_id, count):
    """Section-boundary count finalisation (identity without an active scope)."""
    scope = _ACTIVE_SCOPE.get()
    if scope is None:
        return count
    return scope.finalise(check_id, count)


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
