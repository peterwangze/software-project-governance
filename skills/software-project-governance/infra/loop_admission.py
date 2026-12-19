#!/usr/bin/env python3
"""Dependency blocking + WIP budget admission control (executable Loop Engine).

FEAT-007 (ADR-014 §5.3, §5.4, 0.68.0). Product code, authorized by Design Review
APPROVED_WITH_NOTES/0 (EVD-841~843).

This module makes the dependency graph **executable** and records a per-tier
**WIP (work-in-progress) line** — the executable form of the architecture
ADR's "stacked loops / parallel review loops" discipline (bounded concurrency,
no unbounded fan-out). The module default line is disclosure-only; a project
override or an explicit caller budget is the enforced cap.

As of 0.102.1, first work claims a slot. Only active units in the tier with a
committed positive integer CAS version occupy a slot.

**Historical scope (FEAT-007, 0.68.0):**

  - :func:`check_admission` — the §5.3 admission check. For each dep in the
    unit's ``dependencies`` whose ``gate_state.status != "passed"``, the unit
    is denied admission (a ``dependency_block`` event is recorded). If all
    dependencies pass, the WIP budget is checked.
  - :func:`check_wip_budget` — the §5.4 WIP cap. Counts active units in the
    unit's tier; a project override (or an explicit caller budget) at/over its
    limit denies (a ``wip_deny`` event is recorded); otherwise admits (a
    ``wip_admit`` event is recorded). The module default line itself is
    disclosure-only (FIX-708 R7, design L2): going over it admits with
    ``payload.over_default_budget = true`` and the reason 「默认线只披露」.
  - :class:`AdmissionResult` / :class:`WIPResult` — the frozen result dataclasses.

**Constraints honored:**

  - Admission checks leave runtime state unchanged. They can record an audit
    event when a log is supplied. A native first-work quota denial preserves
    an active unit at plan/CAS 0. Registration with unmet dependencies keeps
    the unit dormant. A WIP denial does not trip the fuse.
  - The event-log append is best-effort: when ``log_path`` is None or the
    caller does not want events written, the checks still return correct
    results (the events are returned in the result for the caller to append).
  - RISK-037 / RISK-042 remain open.

Usage:
    from loop_admission import check_admission, check_wip_budget

    result = check_admission("shitu.story.Skeleton", runtime_file=path)
    if result.admitted:
        ...  # activate the unit (deps passed; WIP admitted — the default line discloses)
    else:
        ...  # result.reason / result.blocking_dependencies / result.wip_tier

The default WIP budgets (§5.4 table) are the module-level
:data:`WIP_BUDGET_DEFAULTS` constant.
"""

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

# loop_event_log is a peer module. The admission check records
# dependency_block / wip_admit / wip_deny events there.
import loop_event_log  # noqa: E402


# ═══════════════════════════════════════════════════════════════════════════
# WIP budget defaults (ADR-014 §5.4 table)
# ═══════════════════════════════════════════════════════════════════════════

# Default max concurrent ``active`` units per tier (§5.4). Tunable per
# project-type preset in principle; this is the conservative baseline the
# architecture ADR's risk-profile reasoning derived.
WIP_BUDGET_DEFAULTS = {
    "setup": 1,
    "inner": 5,
    "middle": 2,
    "outer": 1,
}

# ═══════════════════════════════════════════════════════════════════════════
# Result dataclasses
# ═══════════════════════════════════════════════════════════════════════════


@dataclass
class WIPResult:
    """Outcome of :func:`check_wip_budget` (§5.4).

    Attributes:
        admitted: True iff the unit may join (under budget, or over the
            disclosure-only default line).
        reason: short diagnostic.
        tier: the tier this check was for.
        active_count: the measured number of occupants, or None when unmeasured.
        budget: the tier's WIP budget.
        event: the ``wip_admit`` / ``wip_deny`` event dict that would be
            appended to the log (None when no event is produced).
    """
    admitted: bool
    reason: str = ""
    tier: object = None
    active_count: Optional[int] = None
    budget: int = 0
    event: dict = None
    occupants: list = field(default_factory=list)
    budget_source: str = "default"


@dataclass
class AdmissionResult:
    """Outcome of :func:`check_admission` (§5.3 + §5.4).

    Attributes:
        admitted: True iff the unit may activate (all deps passed AND WIP
            admitted — the default line discloses over-budget admission).
        reason: short diagnostic (which check denied admission, if any).
        blocking_dependencies: list of dep ``flow_unit_id``s whose gates have
            not passed (empty when the unit was not dependency-blocked).
        wip_tier: the tier used for the WIP check (the unit's
            ``active_loop_tier``, or the ``tier`` arg if the unit has none).
        wip_active_count: measured active units, or None if no measurement was made.
        wip_budget: the tier's WIP budget.
        events: the list of event dicts (dependency_block / wip_deny /
            wip_admit) produced by this check, for the caller to append.
    """
    admitted: bool
    reason: str = ""
    blocking_dependencies: list = field(default_factory=list)
    wip_tier: object = None
    wip_active_count: Optional[int] = None
    wip_budget: int = 0
    events: list = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════════
# Runtime file I/O helpers (mirror loop_paro_engine / loop_gate_processor)
# ═══════════════════════════════════════════════════════════════════════════


_UNREADABLE = object()
_MISSING_PARENT = object()


def _load_runtime(runtime_path):
    """Keep a failed read distinct from a successfully parsed JSON null."""
    if runtime_path is None:
        return _UNREADABLE
    try:
        path = Path(runtime_path)
        if not path.is_file():
            return _UNREADABLE
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return _UNREADABLE


def _find_unit(payload, unit_id):
    """Return the unit dict for ``unit_id`` or None."""
    if not isinstance(payload, dict):
        return None
    flow_units = payload.get("flow_units")
    if not isinstance(flow_units, list):
        return None
    for unit in flow_units:
        if isinstance(unit, dict) and unit.get("flow_unit_id") == unit_id:
            return unit
    return None


def _loop_state_of(unit):
    ls = unit.get("loop_state")
    return ls if isinstance(ls, dict) else {}


def _gate_state_of(unit):
    gs = unit.get("gate_state")
    return gs if isinstance(gs, dict) else {}


def _tier_of(unit, fallback=None):
    """Return the unit's active_loop_tier (or ``fallback`` if absent)."""
    tier = _loop_state_of(unit).get("active_loop_tier")
    if isinstance(tier, str) and tier:
        return tier
    return fallback


# ═══════════════════════════════════════════════════════════════════════════
# WIP budget check (ADR-014 §5.4)
# ═══════════════════════════════════════════════════════════════════════════


def check_wip_budget(tier, *, runtime_file, budgets=None, actor="admission",
                     unit_id=None, log_path=None, count_self=False, enclosing_unit=None):
    """Check whether a new active unit may join ``tier`` (§5.4).

    Counts the active units in ``tier`` that have committed a positive CAS.

    A **project override** (``.governance/loop-wip-budget.json``) or an
    **explicit caller budget** is a deliberate cap: at/over its limit admission
    is DENIED and a ``wip_deny`` event is recorded (or returned in
    :attr:`WIPResult.event`). The module **default line** is disclosure-only
    (FIX-708 R7, design §7 L2): at/over it admission is GRANTED, the event is
    ``wip_admit`` with ``payload.over_default_budget = true``, and the reason
    is 「默认线只披露」. Under every line admission is GRANTED with
    ``wip_admit``.

    Args:
        tier: the loop tier (``setup|inner|middle|outer``).
        runtime_file: path to ``flow-unit-runtime.json``.
        budgets: optional override of :data:`WIP_BUDGET_DEFAULTS` (a dict
            mapping tier → max). None → use the defaults.
        actor: the actor string for the recorded event.
        unit_id: optional — the unit_id for the recorded event (so the log
            shows which unit was admitted/denied).
        log_path: optional event-log path. When given, the wip_admit/wip_deny
            event is appended to the log. When None, the event is returned in
            :attr:`WIPResult.event` but NOT written.
        count_self: when True AND ``unit_id`` matches an already-active unit
            in this tier, that unit is excluded from the count (so a
            re-evaluation of an already-active unit does not count itself
            against the budget). Default False (a NEW unit is being admitted).

    Returns:
        WIPResult. A read or JSON decoding failure is advisory for a known
        tier. A decoded snapshot with invalid occupancy facts is refused.
        Both have an unknown count and no audit event. Unknown tiers have
        budget zero and are always denied.
    """
    runtime_path = Path(runtime_file) if runtime_file is not None else None
    project_budget = None
    if not isinstance(budgets, dict) and runtime_path is not None:
        from loop_wip_budget import budget_for_runtime
        project_budget = budget_for_runtime(runtime_path)
    budget, source, _ = _budget_limit(budgets, tier, project_budget)
    payload = _load_runtime(runtime_path)

    if payload is _UNREADABLE:
        return WIPResult(
            admitted=isinstance(tier, str) and tier in WIP_BUDGET_DEFAULTS,
            reason="runtime file missing/corrupt; WIP occupancy unknown",
            tier=tier, budget=budget, budget_source=source,
        )
    result = evaluate_wip_budget(payload, tier, budgets=budgets, actor=actor,
                                 unit_id=unit_id, enclosing_unit=enclosing_unit, count_self=count_self,
                                 display=str(runtime_path), project_budget=project_budget)
    if log_path is not None and result.event is not None:
        loop_event_log.append_event(result.event, log_path=log_path)
    return result


def occupied_tier(unit):
    """Return the tier whose slot this unit currently holds."""
    status = unit.get("runtime_status")
    if status in ("dormant", "blocked", "withdrawn", "completed"):
        return None
    identity = unit["flow_unit_id"]
    if status != "active":
        raise ValueError(f"{identity}: invalid runtime_status")
    state = _loop_state_of(unit)
    version = state.get("cas_version")
    if type(version) is not int or version < 0:
        raise ValueError(f"{identity}: loop_state.cas_version must be a non-negative integer")
    tier = state.get("active_loop_tier")
    if not isinstance(tier, str) or tier not in WIP_BUDGET_DEFAULTS:
        raise ValueError(f"{identity}: invalid loop_state.active_loop_tier")
    return tier if version > 0 else None


def _wip_ancestors(parents, unit_id, enclosing_unit):
    """Follow only the chain to be excluded; an explicit null ends a stored chain."""
    parent = enclosing_unit if enclosing_unit is not None else parents.get(unit_id)
    path = [str(unit_id)] if unit_id is not None else []
    ancestors = set()
    while parent is not None:
        if not isinstance(parent, str) or not parent:
            problem = "missing" if parent is _MISSING_PARENT else "invalid"
            raise ValueError(f"{problem} parent_unit_id at {' -> '.join(path) or '(candidate)'}")
        path.append(parent)
        if parent == unit_id or parent in ancestors:
            raise ValueError(f"parent cycle: {' -> '.join(path)}")
        if parent not in parents:
            raise ValueError(f"unknown parent: {' -> '.join(path)}")
        ancestors.add(parent)
        parent = parents[parent]
    return ancestors


def wip_occupants(payload, tier, *, unit_id=None, count_self=False, enclosing_unit=None):
    """Sorted holders in a native snapshot. Invalid occupancy facts raise ValueError."""
    from checks.flow_unit_runtime_v2 import native_origin_issue
    if origin := native_origin_issue(payload, "occupancy source"):
        raise ValueError(origin)
    units = payload.get("flow_units")
    if not isinstance(units, list):
        raise ValueError("flow_units must be a list")
    parents = {}
    occupants = set()
    for index, unit in enumerate(units):
        identity = unit.get("flow_unit_id") if isinstance(unit, dict) else None
        if not isinstance(identity, str) or not identity or identity in parents:
            raise ValueError(f"flow_units[{index}]: missing or duplicate flow_unit_id")
        parents[identity] = unit.get("parent_unit_id", _MISSING_PARENT)
        holder = occupied_tier(unit)
        if holder is not None and holder == tier:
            occupants.add(identity)
    ancestors = _wip_ancestors(parents, unit_id, enclosing_unit)
    if count_self:
        ancestors.add(unit_id)
    return sorted(occupants - ancestors)


def _budget_limit(budgets, tier, project_budget):
    """Return (limit, source, known_tier) — the one place tier knowledge is computed."""
    known = isinstance(tier, str) and tier in WIP_BUDGET_DEFAULTS
    if isinstance(budgets, dict):
        return (budgets.get(tier, 0) if known else 0), "explicit", known
    if not known:
        return 0, "default", known
    if project_budget is not None:
        return project_budget.limits[tier], project_budget.source(tier), known
    return WIP_BUDGET_DEFAULTS[tier], "default", known


def evaluate_wip_budget(payload, tier, *, budgets=None, actor="admission", unit_id=None,
                        count_self=False, enclosing_unit=None, display="flow-unit-runtime.json",
                        project_budget=None):
    """Decide using the caller's snapshot. The caller owns the commit and audit write.

    Only the module default line is disclosure-only. A project or explicit
    budget still denies at/over its limit.
    """
    budget, source, known = _budget_limit(budgets, tier, project_budget)
    try:
        occupants = wip_occupants(payload, tier, unit_id=unit_id, count_self=count_self, enclosing_unit=enclosing_unit)
    except ValueError as exc:
        return WIPResult(admitted=False, reason=f"{display}: WIP occupancy unknown: {exc}",
                         tier=tier, budget=budget, budget_source=source)
    count = len(occupants)
    # FIX-708 R7 (design §7 L2 / DEC-638, DEC-639, DEC-640, P11): the default
    # line is one every admission would be continued past, so it only
    # discloses. A project override or an explicit caller budget denies.
    over_default = known and source == "default" and count >= budget
    allowed = count < budget or over_default
    facts = {"tier": tier, "budget": budget, "occupants": occupants,
             "effective_budget": budget, "budget_source": source}
    if allowed:
        facts["active_count_after"] = count + 1
        if over_default:
            facts["active_count"] = count
            facts["over_default_budget"] = True
            reason = f"tier {tier!r} active={count} >= default budget={budget}; 默认线只披露; occupants={occupants}"
        else:
            reason = f"tier {tier!r} active={count} < budget={budget}; admit"
    else:
        facts["active_count"] = count
        reason = f"tier {tier!r} active={count} >= budget={budget}; deny; occupants={occupants}; budget_source={source}"
    ev = loop_event_log.build_event(unit_id or "(unspecified)", "wip_admit" if allowed else "wip_deny",
                                    cas_version=None, from_version=None, actor=actor, tier=tier, payload=facts,
                                    reason=("默认线只披露" if over_default else
                                            "WIP under budget" if allowed else "WIP over budget"))
    return WIPResult(admitted=allowed, reason=reason, tier=tier, active_count=count,
                     budget=budget, occupants=occupants, event=ev, budget_source=source)


# ═══════════════════════════════════════════════════════════════════════════
# Dependency blocking + WIP admission (ADR-014 §5.3)
# ═══════════════════════════════════════════════════════════════════════════


def check_admission(unit_id, *, runtime_file, tier=None, budgets=None,
                    actor="admission", log_path=None):
    """Check admission for ``unit_id``: dependency gate + WIP budget (§5.3).

    Algorithm:

      1. LOAD the unit. If absent/missing → deny (cannot admit an unknown
         unit).
      2. For each ``dep_id`` in ``unit.dependencies``: load the dep unit; if
         its ``gate_state.status != "passed"`` → collect it as a blocking
         dependency.
      3. If any blocking dependency → DENY, record a ``dependency_block``
         event, and return (WIP is not checked — dependency blocking takes
         precedence).
      4. Else check the WIP budget (:func:`check_wip_budget`) for the unit's
         tier. The WIP result's admit/deny decision is the admission result.

    Args:
        unit_id: the flow_unit_id seeking admission.
        runtime_file: path to ``flow-unit-runtime.json``.
        tier: override the WIP-check tier. None → use the unit's
            ``loop_state.active_loop_tier``.
        budgets: optional WIP-budget override (see :func:`check_wip_budget`).
        actor: the actor string for recorded events.
        log_path: optional event-log path. When given, the
            dependency_block / wip_admit / wip_deny events are appended.

    Returns:
        AdmissionResult. Never raises. ``admitted`` is True ONLY when all
        dependencies passed AND the WIP check admitted.
    """
    runtime_path = Path(runtime_file) if not isinstance(runtime_file, Path) else runtime_file
    payload = _load_runtime(runtime_path)
    if not isinstance(payload, dict):
        return AdmissionResult(
            admitted=False,
            reason="runtime file missing/corrupt; cannot admit unit {0!r}".format(unit_id),
            events=[],
        )
    from checks.flow_unit_runtime_v2 import native_origin_issue
    if origin := native_origin_issue(payload, runtime_path.name):
        return AdmissionResult(admitted=False, reason=origin)
    unit = _find_unit(payload, unit_id)
    if unit is None:
        return AdmissionResult(
            admitted=False,
            reason="flow_unit_id {0!r} not found in runtime file".format(unit_id),
            events=[],
        )

    events = []

    # ── Step 2-3: dependency blocking. ──────────────────────────────────────
    deps = unit.get("dependencies")
    deps = list(deps) if isinstance(deps, list) else []
    blocking = []
    for dep_id in deps:
        if not isinstance(dep_id, str) or not dep_id:
            continue
        dep_unit = _find_unit(payload, dep_id)
        if dep_unit is None:
            # An unknown dependency blocks (fail-closed: cannot confirm it
            # passed). This is the safer default — a typo'd dep id should not
            # silently admit the unit.
            blocking.append(dep_id)
            continue
        complete = dep_unit.get("runtime_status") == "completed"
        if not complete:
            blocking.append(dep_id)

    if blocking:
        ev = loop_event_log.build_event(
            unit_id, "dependency_block",
            cas_version=None, from_version=None, actor=actor,
            from_phase=None, to_phase=None, gate_id=None,
            tier=_tier_of(unit, fallback=tier),
            payload={"unit_id": unit_id, "blocking_dependencies": list(blocking)},
            reason="dependencies not passed",
        )
        events.append(ev)
        if log_path is not None:
            loop_event_log.append_event(ev, log_path=log_path)
        return AdmissionResult(
            admitted=False,
            reason="blocked by {0} unpassed dependencies: {1}".format(
                len(blocking), blocking),
            blocking_dependencies=blocking,
            wip_tier=_tier_of(unit, fallback=tier),
            events=events,
        )

    # ── Step 4: WIP budget. ─────────────────────────────────────────────────
    wip_tier = _tier_of(unit, fallback=tier)
    wip = check_wip_budget(
        wip_tier, runtime_file=runtime_path, budgets=budgets, actor=actor,
        unit_id=unit_id, log_path=log_path,
    )
    # The WIP check already appended its event (when log_path given). Surface
    # it in the result's events for callers that don't pass log_path.
    if wip.event is not None:
        events.append(wip.event)
    return AdmissionResult(
        admitted=wip.admitted,
        reason=wip.reason,
        blocking_dependencies=[],
        wip_tier=wip.tier,
        wip_active_count=wip.active_count,
        wip_budget=wip.budget,
        events=events,
    )


__all__ = [
    "WIP_BUDGET_DEFAULTS",
    "WIPResult",
    "AdmissionResult",
    "wip_occupants",
    "evaluate_wip_budget",
    "check_wip_budget",
    "check_admission",
]


if __name__ == "__main__":  # pragma: no cover - manual smoke
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    print("WIP_BUDGET_DEFAULTS = {0}".format(WIP_BUDGET_DEFAULTS))
