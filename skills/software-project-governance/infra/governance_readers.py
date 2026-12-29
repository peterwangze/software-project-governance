"""Read models shared by the CLI, session bootstrap and local dashboard."""

import json
import re
from collections import defaultdict, namedtuple
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path


_health_snapshot = ContextVar("health_snapshot", default=None)
_READ_FRESH = object()


@contextmanager
def health_snapshot():
    """Share read-only facts among observers of this one health pass."""
    slot = [{}]
    token = _health_snapshot.set(slot)
    try:
        yield
    finally:
        slot[0] = None
        _health_snapshot.reset(token)


def read_health_snapshot(reader, *args, inactive=_READ_FRESH):
    """Capture a fact at first use. Standalone readers always re-read it."""
    slot = _health_snapshot.get()
    snapshot = slot[0] if slot is not None else None
    if snapshot is None:
        return reader(*args) if inactive is _READ_FRESH else inactive
    key = (reader, *args)
    if key not in snapshot:
        snapshot[key] = reader(*args)
    return snapshot[key]


def health_snapshot_active():
    """True inside one active read-only health pass."""
    slot = _health_snapshot.get()
    return slot is not None and slot[0] is not None


def _learning_view(root, unit, *, latest_only, owner=None):
    fields = {key: unit[key] for key in ("intent", "source_learning") if unit.get(key)}
    entries = unit.get("learning") or []
    if entries:
        from loop_learning import learning_evidence_issue

        fields["learning_count"] = len(entries)
        if latest_only:
            # Keep the latest choice and the latest opportunity, in recorded order.
            last = {entry["kind"]: index for index, entry in enumerate(entries) if entry["kind"] != "note"}
            entries = [entries[index] for index in sorted(last.values())]
        projected = []
        for entry in entries:
            issue = learning_evidence_issue(root, entry)
            detail = dict(entry, evidence_issue=issue)
            if entry.get("candidate"):
                from loop_revalidation import decision_view
                detail["revalidation"] = decision_view(root, unit, owner or unit, entry)
            projected.append(detail)
        fields["learning"] = projected
    return fields


def _summarize_materials(loops):
    """Project routing and integrity signals; detailed observations belong to a scoped lookup."""
    for unit in loops["units"]:
        unit["evidence_refs"] = unit["evidence_refs"][-1:]
        if contract := unit.get("root_contract"):
            contract["revisions"] = [
                {key: event[key] for key in ("id", "kind", "evidence") if key in event}
                for event in contract["revisions"][-1:]
            ]
        if entries := unit.get("learning"):
            unit["learning"] = [
                {key: entry[key] for key in ("id", "kind", "evidence_issue", "revalidation") if key in entry}
                | ({"evidence": entry["evidence"]} if entry.get("evidence_issue") else {})
                for entry in entries
            ]


def registered_lock_tasks(root):
    """Read one dispatch registry. An unavailable or inconsistent ledger cannot prove absence."""
    path = Path(root) / ".governance" / "agent-locks.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(key), dict)
                                             for key in ("active_tasks", "file_locks")):
        return None
    from governance_store import _validate_locks_schema
    if _validate_locks_schema(data):
        return None
    tasks = data["active_tasks"]
    for lock in data["file_locks"].values():
        owner = lock["locked_by"]
        if not isinstance(owner, str) or owner not in tasks:
            return None
    return frozenset(tasks)


def task_lock_remedy(task_id, registered_tasks):
    if not task_id or registered_tasks is None or task_id in registered_tasks:
        return None
    from governance_store import _TASK_ID_RE
    target = task_id if _TASK_ID_RE.fullmatch(task_id) else "<任务编号>"
    return ("停放时释放的锁不恢复；派发前按 M7.6a 重新取锁："
            f"agent-locks-acquire --task {target} --files <项目相对路径>。")


def _project_wip(view, runtime, config, *, coherent):
    """Describe capacity using only the snapshot this status query has already validated."""
    from functools import lru_cache
    from loop_admission import WIP_BUDGET_DEFAULTS, occupied_tier, wip_occupants

    @lru_cache(maxsize=None)
    def capacity(tier, parent=None):
        budget = config.limits.get(tier)
        holders = [] if coherent and view["state"] == "empty" else None
        issue = None
        if not coherent:
            issue = "Cannot confirm a consistent WIP budget and occupancy snapshot; retry loop status."
        elif budget is None:
            issue = "No current tier is recorded for this unit."
        elif runtime is not None:
            try:
                holders = wip_occupants(runtime, tier, enclosing_unit=parent)
            except ValueError as exc:
                issue = str(exc)
        count = len(holders) if holders is not None else None
        return {"budget": budget, "effective_budget": budget, "budget_source": config.source(tier),
                "occupied": count, "occupants": holders,
                "available": max(0, budget - count) if count is not None else None,
                **({"reason": issue} if issue else {})}

    levels = {tier: capacity(tier) for tier in WIP_BUDGET_DEFAULTS}
    view["summary"]["wip_by_tier"] = levels
    view["summary"]["wip_coherent"] = coherent
    view["summary"]["wip_diagnostics"] = config.diagnostics
    if runtime is None:
        return
    for unit, item in zip(runtime["flow_units"], view["units"]):
        tier = unit["loop_state"]["active_loop_tier"]
        # The native validator has checked the parent relation; siblings share a view.
        slots = capacity(tier, unit["parent_unit_id"])
        try:
            owns_slot = occupied_tier(unit) is not None
        except ValueError:
            owns_slot = None
        status = item["runtime_status"]
        line_effect = None
        if status in ("unverified", "blocked", "withdrawn", "completed"):
            reason = item["next_action"]
        elif item.get("dependency_evidence_issue"):
            status, reason = "unverified_dependency", item["dependency_evidence_issue"]
        elif item["waiting_on"]:
            status, reason = "waiting_on_dependencies", "Unresolved dependencies: " + ", ".join(item["waiting_on"])
        elif slots["available"] is None:
            status, reason = "unknown", slots["reason"]
        elif owns_slot:
            status, reason = "occupying", "This unit already holds a slot for continued work."
        elif item["fuse_tripped"] or item["gate_status"] == "escalated":
            # KI1 item 9 (RB-N1) / KI2 item 8: DEFENSIVE branch. A real fuse
            # write sets runtime_status="blocked" together with the flag, so
            # the earlier blocked branch above already returns the unit's own
            # next-step sentence; this branch only catches hand-made or
            # inconsistent records (fuse flag true, status not blocked) and
            # still avoids the default-line "can still request a slot"
            # wording next to it.
            status, reason = "blocked", item["next_action"]
        elif slots["available"] == 0:
            # FIX-708 R7S (DEC-639, DEC-640): budget_full is the occupancy
            # fact in both cases; only the line's effect on admission differs.
            if slots["budget_source"] == "default":
                status, line_effect = "budget_full", "disclosure_only"
                reason = ("Tier {0} is at or over the default WIP line; the default line only "
                          "discloses (it does not block admission) — this unit can still "
                          "request a slot.").format(tier)
            else:
                status, line_effect = "budget_full", "limits_admission"
                reason = "No slot is available for this unit in the current tier."
        elif unit.get("recheck"):
            status, reason = "waiting_for_recheck", "The historical recheck can request a slot to resume."
        else:
            status, reason = "waiting_for_first_work", "Waiting to request a slot at the first work step."
        item["wip"] = dict(slots, tier=tier, occupies_slot=owns_slot, state=status, reason=reason,
                           **({"line_effect": line_effect} if line_effect else {}))


def _read_loop_runtime(path):
    """Return native runtime and its own validity, independently of budget settings."""
    from checks.flow_unit_runtime_v2 import missing_runtime_issue, validate_native_loop_payload

    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if issue := missing_runtime_issue(path):
            return None, {"state": "invalid", "runtime_found": False, "message": issue, "issues": [issue]}
        return None, {"state": "empty", "runtime_found": False,
                      "message": "No work units recorded. Start a unit with loop start."}
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        return None, {"state": "invalid", "runtime_found": True, "message": f"Cannot read {path.name}: {exc}"}

    try:
        issues = validate_native_loop_payload(state, display=path.name)
    except (TypeError, ValueError, KeyError, RecursionError) as exc:
        issues = [f"Invalid loop runtime: {exc}"]
    if issues:
        return None, {"state": "invalid", "runtime_found": True, "message": issues[0], "issues": issues}
    return state, {"state": "empty", "runtime_found": True}


def _loop_wip_sample(root, path):
    from loop_wip_budget import read_budget

    for _ in range(3):
        first = read_budget(root)
        runtime, flags = _read_loop_runtime(path)
        last = read_budget(root)
        if first.identity is not None and first.identity == last.identity:
            return runtime, flags, last, True
    return runtime, flags, last, False


def loop_state(root, *, latest_learning_only=False, include_wip=False):
    """Read and validate one committed snapshot for every unit in this project."""
    root = Path(root)
    slot = _health_snapshot.get()
    if slot is None or slot[0] is None:
        # One read-only status pass: every observer shares its ledger reads.
        with health_snapshot():
            return _project_loop_state(root, latest_learning_only, include_wip)
    if include_wip:
        return _project_loop_state(root, latest_learning_only, include_wip)
    return deepcopy(read_health_snapshot(_project_loop_state, root, latest_learning_only, False))


def _project_loop_state(root, latest_learning_only, include_wip):
    path = root / ".governance" / "flow-unit-runtime.json"
    if include_wip:
        state, flags, config, coherent = _loop_wip_sample(root, path)
    else:
        state, flags = _read_loop_runtime(path)
    summary = {"total_units": 0, "active_loops": 0,
               "by_tier": dict.fromkeys(("setup", "inner", "middle", "outer"), 0)}
    view = {"no_global_stage": True, "units": [], "summary": summary, "disclosures": [], **flags}

    def result(report, runtime=None):
        if include_wip:
            _project_wip(report, runtime, config, coherent=coherent)
        return report

    if state is None:
        return result(view)

    units = state["flow_units"]
    registered_tasks = registered_lock_tasks(root)
    from loop_alignment import StatusProductFrontiers, root_unit, scope_successors, acceptance_successors, view as contract_view
    from loop_revalidation import exit_issue
    by_id = {unit["flow_unit_id"]: unit for unit in units}
    successors = scope_successors(units)
    historical = acceptance_successors(units)
    issues_by_id = {}
    receipt_errors = {}
    exit_errors = {}
    product_scopes = {}
    children = defaultdict(list)
    for unit in units:
        if unit.get("parent_unit_id"):
            children[unit["parent_unit_id"]].append(unit["flow_unit_id"])
    receipts = {}
    ledger = None
    from checks.loop_receipts import (PublishedReceiptScan, receipt_purpose,
                                      shared_review_ledger, verify_attempt)
    published_scan = PublishedReceiptScan(u["gate_history"][-1]["evidence_ref"] for u in units if u.get("gate_history"))
    with receipt_purpose("history") as receipt_context:
        for unit in units:
            history = unit.get("gate_history") or []
            if not history:
                continue
            key, latest = unit["flow_unit_id"], history[-1]
            receipts[key] = latest
            receipt_verified = False
            try:
                if ledger is None and latest["evidence_ref"].startswith("review-"):
                    ledger = shared_review_ledger(root)
                verify_attempt(root, unit, latest, len(history) - 1, ledger=ledger, published_scan=published_scan)
                receipt_verified = True
                if unit["runtime_status"] == "completed" and key not in historical:
                    scan = StatusProductFrontiers(units) if include_wip else None
                    issue = exit_issue(root, unit, root_unit(unit, by_id),
                                       prerequisites=scan if scan is not None else True)
                    if scan is not None and scan.frontiers:
                        product_scopes[key] = scan.frontiers
                    if issue:
                        issues_by_id[key] = f"{key}: {issue}. Reopen the stale exit with loop recheck --unit {key}."
            except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
                issues_by_id[key] = f"{key}: restore or verify {latest['evidence_ref']} ({exc})"
            if include_wip and key in issues_by_id:
                # A historical link may consume its signed receipt even if its current exit is stale.
                errors = exit_errors if receipt_verified else receipt_errors
                errors[key] = issues_by_id[key]
    if receipt_context.disclosures:
        items = list(receipt_context.disclosures)
        view["disclosures"] = [{"kind": "pruned_review_pins", "count": len(items),
                                "items": items[:5], "items_truncated": len(items) > 5}]

    def check_receipt(required, history):
        if issue := receipt_errors.get(required["flow_unit_id"]):
            raise ValueError(issue)

    def check_exit(required):
        if issue := exit_errors.get(required["flow_unit_id"]):
            raise ValueError(issue)

    def dependency_waits(unit, *, include_children=False):
        from loop_workflow import _dependency_waits
        return _dependency_waits(unit, by_id, historical, children, check_receipt, check_exit,
                                 children=include_children)

    # Keep the overall warning for a product with incomplete prerequisites. A
    # dependent consumes each signed exit separately and then follows its graph.
    for key, frontiers in product_scopes.items():
        if key in issues_by_id:
            continue
        for frontier in frontiers.values():
            try:
                waiting = dependency_waits(frontier, include_children=True)
                if not waiting:
                    continue
                issue = "unresolved work: " + ", ".join(waiting)
            except ValueError as exc:
                issue = str(exc)
            issues_by_id[key] = f"{key}: delivery scope: {issue}."
            break

    if issues_by_id:
        # An exit consumes the exit receipts of its dependencies and children.
        # Propagate missing trust through those links without rereading receipts.
        consumers = defaultdict(set)
        completed = {u["flow_unit_id"] for u in units if u["runtime_status"] == "completed"}
        for unit in units:
            key, parent = unit["flow_unit_id"], unit.get("parent_unit_id")
            if parent in completed:
                consumers[key].add(parent)
            if key in completed:
                for dependency in unit["dependencies"]:
                    if dependency != unit.get("continues_contract"):
                        consumers[dependency].add(key)
        pending = [(key, key) for key in issues_by_id]
        while pending:
            key, original = pending.pop()
            for dependent in consumers[key]:
                if dependent not in issues_by_id:
                    issues_by_id[dependent] = f"{dependent}: prerequisite evidence is unverified. {issues_by_id[original]}"
                    pending.append((dependent, original))
    unfinished = {unit["flow_unit_id"] for unit in units if unit["runtime_status"] != "completed"} | set(issues_by_id)
    selected = {(unit.get("previous_unit_id"), unit["source_learning"])
                for unit in units if unit.get("source_learning")}
    gov_dir = root / ".governance"
    task_face_cache = {}
    goal_face_cache = {}
    goal_snapshot_cache = {}
    for unit in units:
        loop = unit["loop_state"]
        gate = unit["gate_state"]
        tier = loop["active_loop_tier"]
        active = loop["active_loop"]
        if active:
            summary["active_loops"] += 1
            summary["by_tier"][tier] += 1
        waiting = [key for key in unit["dependencies"] if key in unfinished and not (
            key == unit.get("continues_contract") and by_id[key]["runtime_status"] == "completed")]
        dependency_issue = None
        if include_wip and unit["dependencies"]:
            try:
                waiting = dependency_waits(unit)
            except ValueError as exc:
                dependency_issue = str(exc)
        open_children = [child for child in children[unit["flow_unit_id"]] if child in unfinished]
        returns = loop.get("return_to") or []
        unit_id = unit["flow_unit_id"]
        previous = unit.get("previous_unit_id")
        issue = issues_by_id.get(unit_id)
        receipt = receipts.get(unit_id)
        return_to = returns[-1] if returns else None
        task_id = unit.get("task_id")
        if task_id not in task_face_cache:
            task_face_cache[task_id] = (
                _task_line_review_face(task_id, gov_dir) if task_id
                else {"state": "open"})
        task_face = task_face_cache[task_id]
        goal_key = (task_id, gate["gate_id"])
        if goal_key not in goal_face_cache:
            snapshot = None
            if task_id:
                if task_id not in goal_snapshot_cache:
                    try:
                        from review_record import _goal_line_snapshot
                        goal_snapshot_cache[task_id] = _goal_line_snapshot(
                            gov_dir, task_id)
                    except Exception:  # noqa: BLE001 — face discloses unverified
                        goal_snapshot_cache[task_id] = None
                snapshot = goal_snapshot_cache[task_id]
            goal_face_cache[goal_key] = (
                _goal_line_review_face(task_id, gate["gate_id"], gov_dir,
                                       snapshot=snapshot)
                if task_id else None)
        goal_face = goal_face_cache[goal_key]
        review_line = {"task": {**task_face, "kind": "task"}}
        if goal_face is not None:
            review_line["goal"] = {**goal_face, "kind": "goal"}
        task_parked = task_face.get("state") == "parked"
        task_unverified = task_face.get("state") == "unverified"
        goal_parked = bool(goal_face and goal_face.get("state") == "parked")
        goal_unverified = bool(goal_face and goal_face.get("state") == "unverified")
        parked = task_parked or goal_parked
        suppressed = parked or task_unverified or goal_unverified
        owner = root_unit(unit, by_id)
        learning = _learning_view(root, unit, latest_only=latest_learning_only, owner=owner)
        if contract := contract_view(owner):
            learning["root_contract"] = contract
            if unit.get("criterion_scope"):
                learning["criterion_scope"] = unit["criterion_scope"]
        else:
            learning["root_provenance"] = "legacy: original root contract not recorded; historical goal and receipts retained"
        waiting_action = issue or _pending_unit_action(
            unit, waiting, open_children, suppressed=suppressed)
        # DEC-570: assemble the registered-review sentence once; decorations
        # below may describe the same state but must never change it.
        registered_action = (release_review_next_action(root, unit)[0]
                             if unit.get("release_version") and gate["gate_id"] == "G9" else None)
        next_action = waiting_action or registered_action or _active_unit_action(
            unit, return_to, root, suppressed=suppressed)
        recovery_note = None
        if not issue and unit_id in successors:
            learning["scope_successors"] = successors[unit_id]
            next_action = "Historical scoped exit. Continue with " + ", ".join(successors[unit_id]) + "."
        elif not issue and not waiting and not open_children:
            from loop_revalidation import recovery
            gaps, recovered_action = recovery(
                root, unit, owner, learning, next_action)
            if gaps:
                learning["criterion_gaps"] = gaps
            if suppressed:
                if recovered_action and recovered_action != next_action:
                    recovery_note = recovered_action
            else:
                next_action = recovered_action
        task_lock_note = None
        if not waiting_action and unit_id not in successors and unit["runtime_status"] == "active":
            if remedy := task_lock_remedy(unit.get("task_id"), registered_tasks):
                if suppressed:
                    task_lock_note = remedy
                else:
                    next_action = f"{remedy} {next_action}"
        if not issue and unit["runtime_status"] == "completed":
            opportunity = next((entry for entry in reversed(learning.get("learning", []))
                                if entry["kind"] == "opportunity"), None)
            if (opportunity and not opportunity["evidence_issue"]
                    and (unit_id, opportunity["id"]) not in selected):
                next_action += f" Optional next step: review opportunity {opportunity['id']}."
        next_action_note = None
        if registered_action and not waiting_action and not issue and unit_id not in successors:
            # The acceptance sentence is the helper text verbatim; task-lock,
            # recovery and opportunity decorations move to a sibling field.
            if next_action != registered_action:
                next_action_note = next_action.replace(registered_action, "").strip() or next_action
            next_action = registered_action
        if suppressed and not issue and unit["runtime_status"] not in (
                "completed", "withdrawn"):
            if parked:
                goal_guidance = None
                if task_parked:
                    parked_text = task_face.get("guidance") or ""
                else:
                    goal_guidance = render_goal_parked_guidance(
                        goal_id=str(goal_face.get("goal_id") or ""),
                        line_key=goal_face.get("line_key")
                        or "{0}:{1}".format(task_id, gate["gate_id"]),
                        trigger_id=goal_face.get("trigger_id"),
                        trigger_review=goal_face.get("trigger_review"),
                        goal_state=goal_face.get("goal_state") or "RUNNING",
                        tree_stop_pending=bool(
                            goal_face.get("tree_stop_pending")),
                        judgment=goal_face.get("applicability"))
                    parked_text = goal_guidance["text"]
                suffix = _real_blocker_sentence(unit, waiting, open_children)
                next_action = " ".join(
                    part for part in (parked_text, suffix) if part)
                # Addendum 5 E2: an unverifiable handoff asks for verification
                # first and makes no register-then-resume promise.
                can_resume = True
                if task_parked and task_face.get("unverifiable"):
                    can_resume = False
                if (not task_parked and goal_guidance is not None
                        and not goal_guidance.get("command")):
                    can_resume = False
                resume = (_conditional_resume_sentence(
                    unit, waiting, open_children) if can_resume else "")
                if resume:
                    next_action += resume
            else:
                detail = (task_face.get("detail") if task_unverified
                          else (goal_face or {}).get("detail", ""))
                next_action = (
                    "Review line state unverified: {0}. Verify the evidence "
                    "ledger and archive before continuing.".format(detail))
            if task_lock_note:
                next_action_note = (
                    (next_action_note + " ") if next_action_note else ""
                ) + task_lock_note
        if recovery_note:
            next_action_note = (
                (next_action_note + " ") if next_action_note else ""
            ) + recovery_note
        view["units"].append({
            "flow_unit_id": unit_id, "title": unit.get("title") or unit["goal"],
            "task_id": unit.get("task_id"), "unit_type": unit.get("unit_type", "work-unit"),
            "previous_unit_id": previous, "previous_review": receipts.get(previous) if previous not in issues_by_id else None,
            "release_version": unit.get("release_version"),
            "delivery_goal": unit.get("delivery_goal"),
            "entry_tier": unit.get("entry_tier"), "has_acceptance_command": bool(unit.get("acceptance_command")),
            "parent_unit_id": unit.get("parent_unit_id"), "goal": unit.get("goal"),
            "acceptance": unit.get("acceptance"), "runtime_status": "unverified" if issue else unit["runtime_status"],
            "active_loop": active, "active_loop_tier": tier,
            "loop_count": loop["loop_count"], "agent_phase": loop["agent_phase"],
            "fuse_tripped": loop["fuse"]["tripped"], "gate_id": gate["gate_id"],
            "gate_status": "unverified" if issue else gate["status"], "last_gate_result": loop["last_gate_result"],
            "last_review": receipt, "return_to": return_to,
            "evidence_refs": gate["evidence_refs"], "blockers": unit["blockers"],
            "dependencies": unit["dependencies"], "waiting_on": waiting,
            "open_children": open_children,
            "review_line": review_line,
            **({"dependency_evidence_issue": dependency_issue} if dependency_issue else {}),
            "next_action": next_action,
            **({"next_action_note": next_action_note} if next_action_note else {}),
            **learning,
            **({"state": "invalid", "recorded_runtime_status": unit["runtime_status"],
                "recorded_gate_status": gate["status"]} if issue else {}),
        })
    summary["total_units"] = len(view["units"])
    view["state"] = "ready" if view["units"] else "empty"
    if issues_by_id:
        view.update(state="invalid", issues=list(issues_by_id.values()), message="One or more work units have unverifiable evidence.")
    if not view["units"]:
        view["message"] = "No work units recorded. Start a unit with loop start."
    if latest_learning_only:
        _summarize_materials(view)
    return result(view, state)


#: FIX-690 MK6R M1: ONE command shape for the task-level review line's
#: path-switch registration.  The fuse hint, ``infra/TOOLS.md`` TOOL-058 and
#: ``references/behavior-protocol.md`` M7.4 4.6 carry this verbatim;
#: test_loop_workflow reconciles the three and runs the substituted command
#: through the real parser and the real registration entry, so a
#: hand-written copy cannot drift back to a shape the CLI refuses —
#: ``--artifacts`` is argparse-required and the description must carry the
#: writer's ``目标对齐：`` skeleton (>= 30 chars).
TASK_PATH_SWITCH_COMMAND = (
    "evidence-append --type 换路径 --task <task-id> "
    '--description "<change note; 目标对齐：<at least 30 chars>>" '
    '--basis "<fact basis>" --artifacts <artifacts> '
    "--path-trigger-id <trigger-id> "
    "--path-trigger-review <REVIEW-{task}-R{n}> "
    "--path-switch-type <menu-id> "
    '--path-unresolved-findings "<unresolved finding>" '
    "--path-line record_only")

#: FIX-690 MK6R N1/M1: ONE shape for the goal-line path switch.  The review
#: receipt guidance, the fuse hint, TOOL-058 and the behavior protocol carry
#: this verbatim; the old hand-written copies missed ``--idea``.
GOAL_PATH_SWITCH_COMMAND = (
    "goal-bridge --action path-switch --goal <goal-id> "
    "--line-key <task>:<gate> --path-id <path-id> "
    '--switch-type <menu-id> --idea "<idea>" '
    '--unresolved-findings "<unresolved finding>" '
    '--stagnation-evidence "trigger_id=<trigger-id> '
    'trigger_review=<REVIEW-{task}-R{n}>"')

#: FIX-717 4.3: the third command shape — the WHOLE goal (budget or
#: stagnation trigger), no ``--line-key`` and no trigger round.
GOAL_WHOLE_PATH_SWITCH_COMMAND = (
    "goal-bridge --action path-switch --goal <goal-id> "
    "--path-id <path-id> --switch-type <menu-id> "
    '--idea "<idea>" --unresolved-findings "<unresolved finding>" '
    '--stagnation-evidence "trigger_id=<trigger-id>"')


def render_task_path_switch_command(task_id, review_id):
    return (TASK_PATH_SWITCH_COMMAND
            .replace("<task-id>", str(task_id))
            .replace("<REVIEW-{task}-R{n}>", str(review_id)))


def render_goal_path_switch_command(goal_id, line_key, review_id,
                                    trigger_id=None):
    command = (GOAL_PATH_SWITCH_COMMAND
               .replace("<goal-id>", str(goal_id))
               .replace("<task>:<gate>", str(line_key))
               .replace("<REVIEW-{task}-R{n}>", str(review_id)))
    if trigger_id:
        return command.replace("<trigger-id>", str(trigger_id))
    return command.replace("trigger_id=<trigger-id> ", "")


def render_goal_whole_path_switch_command(goal_id, trigger_id):
    return (GOAL_WHOLE_PATH_SWITCH_COMMAND
            .replace("<goal-id>", str(goal_id))
            .replace("<trigger-id>", str(trigger_id)))


def render_task_parked_guidance(*, task_id, parked_row, handoff):
    """FIX-717 4.2 / addendum 5 E2 — the task-level parked guidance face.

    With a verified same-write handoff the executable command carries the
    real task id and trigger round.  Without a conclusion the order is:
    parked fact (with row id) -> integrity diagnostic -> verification path
    -> explicit non-executable marker -> the raw command template; the
    structured ``command`` stays None (addendum 5 E2).
    """
    if handoff and handoff.get("ok"):
        command = render_task_path_switch_command(
            task_id, handoff["trigger_review"])
        text = ("Review line parked ({0}): review rounds on it are refused. "
                "Register new information first — evidence-append --type 换路径 "
                "with a new DEC-<n> or EVD-<n> named in its description or "
                "basis: {1}. Do not ask the user.").format(parked_row, command)
        return {"text": text, "command": command, "unverifiable": False,
                "diagnostic": ""}
    diagnostic = ((handoff or {}).get("diagnostic")
                  or "找不到同一笔写入的主行")
    text = ("Review line parked ({0}): handoff cannot be verified; verify "
            "first — {1}. Verification: evidence ledger and archive "
            "(evidence-log.md, .governance/archive/evidence). "
            "以下仅为参数格式示例，当前不可执行；恢复还需新的 DEC-<n> 或 "
            "EVD-<n>: {2}").format(parked_row, diagnostic,
                                   TASK_PATH_SWITCH_COMMAND)
    return {"text": text, "command": None, "unverifiable": True,
            "diagnostic": diagnostic}


#: FIX-717 N-02: correction note for the old incomplete short form.  It is
#: kept ONLY in the parked-line guard refusal text (existing K-chain
#: assertion face); the status face never prints it.  It is an independent
#: named constant, not a slice of the full command.
GOAL_PARKED_LEGACY_SHORT_FORM_CORRECTION = (
    "The short goal-bridge --action path-switch --line-key form is "
    "incomplete (old usage); the executable shape is:")


def render_goal_parked_guidance(*, goal_id, line_key, trigger_id,
                                trigger_review, goal_state="RUNNING",
                                tree_stop_pending=False,
                                include_legacy_correction=False,
                                judgment=None):
    """Render the goal-line parked guidance under its real conditions.

    With a ``judgment`` from ``goal_bridge.goal_path_switch_judgment`` this
    only formats the already-decided registration facts (M1-01/N1-02).
    The legacy fallback below is retained only for direct callers that
    still pass the old fields.
    """
    if isinstance(judgment, dict):
        if judgment.get("command_kind") == "goal_line_parked":
            j_id = str(judgment.get("trigger_id") or "")
            j_review = str(judgment.get("trigger_review") or "")
            command = render_goal_path_switch_command(
                goal_id=goal_id, line_key=line_key, review_id=j_review,
                trigger_id=j_id)
            correction = ((GOAL_PARKED_LEGACY_SHORT_FORM_CORRECTION + " ")
                          if include_legacy_correction else "")
            text = ("Review line parked ({0}): review rounds on it are "
                    "refused. Register new information first — a new DEC-<n> "
                    "or EVD-<n> in --stagnation-evidence. {1}The executable "
                    "shape is: {2}. Do not ask the user.").format(
                        line_key, correction, command)
            return {"text": text, "command": command, "unverifiable": False,
                    "diagnostic": ""}
        reason = (judgment.get("verify_reason")
                  or "registration cannot be verified")
        text = ("Review line parked ({0}): review rounds on it are refused. "
                "No executable command can be formed — {1}. Verify first with "
                "goal-bridge --action status --goal {2}. Do not ask the "
                "user.").format(line_key, reason, goal_id)
        return {"text": text, "command": None, "unverifiable": True,
                "diagnostic": reason}
    trigger_id = str(trigger_id or "")
    trigger_review = str(trigger_review or "")
    if tree_stop_pending:
        text = ("Review line parked ({0}): review rounds on it are refused. "
                "The DSH tree tail is PENDING — settle the tree tail first; "
                "verify with goal-bridge --action status --goal {1}. Do not "
                "ask the user.").format(line_key, goal_id)
        return {"text": text, "command": None, "unverifiable": True,
                "diagnostic": "tree_stop PENDING"}
    if goal_state != "RUNNING":
        text = ("Review line parked ({0}): review rounds on it are refused. "
                "The goal is {1}; line-level path-switch requires a RUNNING "
                "goal — recover the target path first or verify with "
                "goal-bridge --action status --goal {2}. Do not ask the "
                "user.").format(line_key, goal_state or "not RUNNING", goal_id)
        return {"text": text, "command": None, "unverifiable": True,
                "diagnostic": "goal state {0}".format(goal_state)}
    if not trigger_id or not trigger_review:
        text = ("Review line parked ({0}): the handoff trigger facts are "
                "missing, so no executable command can be formed; verify "
                "first with goal-bridge --action status --goal {1} and "
                "repair the handoff. Do not ask the user.").format(
                    line_key, goal_id)
        return {"text": text, "command": None, "unverifiable": True,
                "diagnostic": "missing handoff trigger_id/trigger_review"}
    command = render_goal_path_switch_command(
        goal_id=goal_id, line_key=line_key, review_id=trigger_review,
        trigger_id=trigger_id)
    correction = ((GOAL_PARKED_LEGACY_SHORT_FORM_CORRECTION + " ")
                  if include_legacy_correction else "")
    text = ("Review line parked ({0}): review rounds on it are refused. "
            "Register new information first — a new DEC-<n> or EVD-<n> in "
            "--stagnation-evidence. {1}The executable shape is: {2}. Do not "
            "ask the user.").format(line_key, correction, command)
    return {"text": text, "command": command, "unverifiable": False,
            "diagnostic": ""}


def _review_pass_dates_index(governance_dir):
    """Per-task pass review dates from the shared review-event rows once."""
    from goal_bridge import _review_event_rows, _review_row_task
    data = _review_event_rows(governance_dir)
    if data.get("ledger_error"):
        return {"ledger_error": data["ledger_error"]}
    by_task = {}
    for item in data.get("rows") or []:
        task = _review_row_task(item)
        if item.get("verdict") in ("APPROVED", "APPROVED_WITH_NOTES"):
            date = str(item.get("timestamp") or "")[:10]
            if len(date) == 10:
                by_task.setdefault(task, []).append(date)
    return {task: sorted(dates) for task, dates in by_task.items()}


def _task_line_review_face(task_id, governance_dir):
    """Read-only task-level review_line face (never exits the status read)."""
    try:
        from goal_bridge import task_line_state
        from task_line_events import (task_line_events,
                                      task_line_parking_handoff)
    except Exception as exc:  # noqa: BLE001 — disclosed as unverified
        return {"state": "unverified", "detail": str(exc)}
    try:
        events = task_line_events(governance_dir, task_id)
        if not events.get("ok"):
            return {"state": "unverified",
                    "detail": str(events.get("reason") or "task line unavailable")}
        try:
            passes = read_health_snapshot(
                _review_pass_dates_index, Path(governance_dir))
        except (AttributeError, ImportError):
            state = task_line_state(governance_dir, task_id, events=events)
            if not state.get("ok"):
                return {"state": "unverified",
                        "detail": str(state.get("reason") or "task line unavailable")}
            parked_row = state.get("parked_row")
        else:
            if passes.get("ledger_error"):
                return {"state": "unverified",
                        "detail": str(passes["ledger_error"])}
            parked_row = events.get("parked_row")
    except Exception as exc:  # noqa: BLE001 — never crash the status face
        return {"state": "unverified", "detail": str(exc)}
    if not parked_row:
        return {"state": "open"}
    try:
        handoff = task_line_parking_handoff(
            governance_dir, task_id, events=events)
    except Exception as exc:  # noqa: BLE001 — no conclusion, never fake one
        handoff = {"ok": False, "parked_row": parked_row,
                   "trigger_review": None, "diagnostic": str(exc)}
    guidance = render_task_parked_guidance(
        task_id=task_id, parked_row=parked_row, handoff=handoff)
    face = {"state": "parked", "parked_row": parked_row,
            "guidance": guidance["text"]}
    if guidance.get("command"):
        face["command"] = guidance["command"]
        face["trigger_review"] = handoff.get("trigger_review")
    else:
        face["unverifiable"] = True
        face["diagnostic"] = guidance.get("diagnostic") or ""
        face["handoff"] = {
            "ok": False,
            "main_row": (handoff or {}).get("main_row"),
            "diagnostic": guidance.get("diagnostic") or "",
        }
    return face


def _goal_line_review_face(task_id, gate, governance_dir, *, snapshot=None):
    """Read-only goal-line parked face shared with the registration guard.

    One validated snapshot is read once and passed to both the parked
    judgment and the usable-line judgment; a failure/read error is
    ``unverified`` with its reason, never "no goal line".
    """
    try:
        from review_record import (goal_line_parked_state, _usable_goal_line,
                                   _goal_line_snapshot)
    except Exception as exc:  # noqa: BLE001 — disclosed as unverified
        return {"state": "unverified", "detail": str(exc)}
    if snapshot is None:
        snapshot = _goal_line_snapshot(governance_dir, task_id)
    state = goal_line_parked_state(
        governance_dir, task_id, gate, snapshot=snapshot)
    kind = state.get("state")
    if kind == "parked":
        return {"state": "parked",
                "goal_id": state.get("goal_id"),
                "line_key": state.get("line_key"),
                "trigger_id": state.get("trigger_id"),
                "trigger_review": state.get("trigger_review"),
                "goal_state": state.get("goal_state") or "RUNNING",
                "tree_stop_pending": bool(state.get("tree_stop_pending")),
                "parked_at": state.get("parked_at"),
                "applicability": state.get("applicability"),
                "verify_reason": state.get("verify_reason") or ""}
    if kind == "unverified":
        return {"state": "unverified", "detail": state.get("detail") or ""}
    usable, _goal_id = _usable_goal_line(
        task_id, governance_dir=governance_dir, snapshot=snapshot)
    if usable == "unreadable":
        detail = (str(snapshot.get("detail") or "")
                  if isinstance(snapshot, dict) else "")
        return {"state": "unverified",
                "detail": detail or "goal line applicability is unreadable"}
    if usable in ("ok", "multiple"):
        return {"state": "see goal-bridge"}
    return None

def _real_blocker_sentence(unit, waiting, open_children):
    """The part of the pending action that still holds while parked."""
    if unit.get("blockers"):
        return "Resolve the blocker and record the evidence."
    if waiting:
        return "Resume after verifying dependencies: " + ", ".join(waiting) + "."
    if open_children:
        from loop_engine import gate_requires_children
        gate = unit["gate_state"]
        if gate_requires_children(gate["gate_id"]):
            return f"Wait for child work before {gate['gate_id']}: " + ", ".join(open_children) + "."
    if unit["runtime_status"] == "blocked" and not unit["loop_state"]["fuse"]["tripped"]:
        return "Resolve the blocker and record the evidence."
    return ""


def _conditional_resume_sentence(unit, waiting, open_children):
    if unit.get("runtime_status") != "blocked":
        return ""
    if not unit["loop_state"]["fuse"]["tripped"]:
        return ""
    if unit.get("blockers") or waiting:
        return ""
    if open_children:
        from loop_engine import gate_requires_children
        if gate_requires_children(unit["gate_state"]["gate_id"]):
            return ""
    return (" 新信息登记成功之后再 `loop resume --unit {0} --evidence <文件> "
            "--actor <角色>`；停放期间不要 resume。".format(
                unit["flow_unit_id"]))


def _pending_unit_action(unit, waiting, open_children, suppressed=False):
    loop, gate = unit["loop_state"], unit["gate_state"]
    fuse = loop["fuse"]["tripped"]
    legacy_escalated = gate["status"] == "escalated" and not fuse
    if fuse or gate["status"] == "escalated":
        # FIX-690: the fuse no longer asks the user. The first 100 characters
        # carry both actions because the resident bootstrap projection clips
        # next_action at that bound; the command shapes follow afterwards.
        # KI2 item 8: the legacy-escalated note is appended at the very END
        # (not as a 47-character prefix) so it cannot push "run loop resume"
        # out of the first 100 characters.
        if legacy_escalated and unit["runtime_status"] != "blocked":
            # KI1 item 3 / KI2 item 8: an escalated gate is only legal when
            # the unit is blocked (core/loop-runtime-contract.json
            # gate_status_by_unit_status), so the runtime validator judges
            # this combination INVALID and the status view never reaches this
            # branch with a healthy record. Kept as a defensive, truthful
            # statement only — no command that resume would refuse.
            return (
                "Legacy escalated status on a non-blocked unit: the loop "
                "runtime validator judges this record invalid (an escalated "
                "gate requires a blocked unit) — repair it as the validator's "
                "diagnostic says.")
        if suppressed:
            return _real_blocker_sentence(unit, waiting, open_children)
        hint = (
            "Fuse tripped: do not ask the user. Register the path switch, then "
            "run loop resume. Goal line (目标线), when this review line is at "
            "its limit: " + GOAL_PATH_SWITCH_COMMAND + ". Task-level line "
            "(任务级线), when the fuse tripped but the review line is not at "
            "its limit: " + TASK_PATH_SWITCH_COMMAND + ". The task id, "
            "description, basis and artifacts are the base required fields of "
            "evidence-append (see its usage entry); the description must carry "
            "目标对齐： with at least 30 characters. Goal line (目标线), when "
            "this task has a usable goal line (a RUNNING goal artifact bound "
            "to the task, bridge enabled) and this review line is at its "
            "limit; otherwise (no usable goal line, bridge disabled, or only "
            "the loop fuse tripped while the review line is not at its "
            "limit) use the task-level line. For the task-level line, the "
            "trigger id can be this review line's latest review receipt id "
            "(it satisfies the shape rule). If the registration is refused, do "
            "not resume: a parked line needs a new decision number or evidence "
            "number before it registers again, and loop resume itself does not "
            "check that registration. Resume: loop resume --unit "
            + unit["flow_unit_id"] + " --evidence <resolution file> "
            "--actor <actor>.")
        if legacy_escalated:
            hint += " Legacy escalated status: treat it as blocked."
        return hint
    if unit["blockers"] or unit["runtime_status"] == "blocked" or gate["status"] == "blocked":
        return "Resolve the blocker and record the evidence."
    if unit["runtime_status"] == "withdrawn":
        return "Withdrawn."
    if unit["runtime_status"] == "completed":
        return "Work unit complete."
    if waiting:
        return "Resume after verifying dependencies: " + ", ".join(waiting) + "."
    if open_children:
        from loop_engine import gate_requires_children
        if gate_requires_children(gate["gate_id"]):
            return f"Wait for child work before {gate['gate_id']}: " + ", ".join(open_children) + "."
    if not loop["active_loop"]:
        if unit.get("contract_revisions"):
            return "Recheck the affected root criteria against the recorded revision and original sample."
        return "Activate the unit when its prerequisites are met."
    return None


_RELEASE_REVIEW_NEXT_ACTION = (
    "Re-run loop gate --unit {unit} --gate {gate} --review {review} "
    "against the existing registration; do not register a new release review.")


def _release_review_text(unit, gate, review_id):
    """The one registered-review sentence (status and gate envelope share it)."""
    return _RELEASE_REVIEW_NEXT_ACTION.format(
        unit=unit.get("flow_unit_id"), gate=gate, review=review_id)


def _review_registration_rows(ledger, unit, gate):
    """DEC-570: a line is (task, gate, unit); sibling units never stand in."""
    task_id = unit.get("task_id")
    unit_id = unit.get("flow_unit_id")
    return [
        event for event in ledger.events
        if event.get("kind") == "review_recorded"
        and isinstance(event.get("payload"), dict)
        and event["payload"].get("task_id") == task_id
        and ((event["payload"].get("loop_binding") or {}).get("gate")) == gate
        and ((event["payload"].get("loop_binding") or {}).get("unit")) == unit_id
        and isinstance(event["payload"].get("review_id"), str)
    ]


def release_review_next_action(root, unit, registration=None):
    """FIX-661: name an already-registered G9 review instead of a new one.

    Read-only. Returns ``(text, review_id)`` when this versioned G9 unit has a
    registered, unconsumed APPROVED/APPROVED_WITH_NOTES review, otherwise
    ``(None, None)``. ``registration`` is the explicit review id a gate refusal
    already verified; without it the ledger is scanned for the highest round on
    this ``(task, gate, unit)`` line. Sibling units sharing the same task+gate
    never qualify (DEC-570): the ledger row must bind
    ``payload.loop_binding.unit`` to this unit, and consumption is proven only
    by this unit's own ``gate_history`` — a review file's
    ``- wiring: pending`` line is never consulted.

    Never raises: status is a read model, so an unreadable ledger falls back to
    the pre-existing status text.
    """
    gate = (unit.get("gate_state") or {}).get("gate_id")
    task_id = unit.get("task_id")
    if gate != "G9" or not unit.get("release_version") or not task_id or not unit.get("flow_unit_id"):
        return None, None
    try:
        from checks.loop_receipts import checked_review_ledger, review_id_from_ref

        history = unit.get("gate_history") or []
        consumed = {review_id_from_ref(item.get("evidence_ref")) for item in history}
        consumed.discard(None)
        ledger = checked_review_ledger(root)
        attempt = len(unit.get("gate_history") or [])
        iteration = (unit.get("loop_state") or {}).get("loop_count")
        rows = [
            event for event in _review_registration_rows(ledger, unit, gate)
            if (event["payload"].get("loop_binding") or {}).get("attempt") == attempt
            and (event["payload"].get("loop_binding") or {}).get("iteration") == iteration
        ]
        if registration is not None:
            row = next((event for event in rows
                        if event["payload"].get("review_id") == registration), None)
            if (row is None or registration in consumed
                    or row["payload"].get("verdict") not in ("APPROVED", "APPROVED_WITH_NOTES")):
                return None, None
            return _release_review_text(unit, gate, registration), registration
        if not rows:
            return None, None
        latest = max(rows, key=lambda event: (event["payload"].get("round", -1), event.get("seq", -1)))
        review_id = latest["payload"]["review_id"]
        if (review_id in consumed
                or latest["payload"].get("verdict") not in ("APPROVED", "APPROVED_WITH_NOTES")):
            return None, None
        return _release_review_text(unit, gate, review_id), review_id
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None, None


def _active_unit_action(unit, return_to, root=None, suppressed=False):
    loop, gate = unit["loop_state"], unit["gate_state"]
    if unit.get("delivery_goal") and gate["gate_id"] == "G9":
        return "Verify the delivered product on the user’s path. Have the host check its independent acceptance receipt and open work."
    if unit.get("release_version") and gate["gate_id"] == "G9":
        if root is not None:
            action, _ = release_review_next_action(root, unit)
            if action:
                return action
        return f"Obtain independent release review and authorization for {unit['release_version']}."
    if unit.get("acceptance_command"):
        return f"Run loop verify --unit {unit['flow_unit_id']} against its acceptance command."
    actions = {
        "plan": "Plan this iteration against the acceptance criteria.",
        "act": "Carry out the planned change.",
        "observe": "Check the result and collect acceptance evidence.",
        "reflect": "Review the evidence against this unit’s gate.",
    }
    if (gate["status"] == "failed" or return_to) and loop["agent_phase"] == "plan":
        if suppressed:
            return None
        return "Rework the recorded finding and repeat its acceptance check."
    if suppressed:
        return None
    return actions[loop["agent_phase"]]


def _section_lines(text, heading, *, prefix=False):
    inside = False
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped == heading or (prefix and stripped.startswith(heading)):
            inside = True
        elif inside and line.startswith("## "):
            break
        elif inside:
            yield line


def config_from_lines(lines):
    config = {}
    for line in lines:
        match = re.match(r"- \*\*(.+?)\*\*:\s*(.+)", line)
        if match:
            config[match.group(1)] = match.group(2)
    return config


def project_config(text):
    return config_from_lines(_section_lines(text, "## 项目配置"))


def project_name(plan, config, root):
    title = re.search(r"^#\s+(.+?)\s*$", plan, re.MULTILINE)
    for name in (config.get("项目名称"), title and title.group(1)):
        if name and not re.fullmatch(r"<[^>]+>", name):
            return name
    return Path(root).name


_PLAN_TOKEN = re.compile(r"`+|[|{\[]")
_JSON_VALUE = json.JSONDecoder()


def plan_table_cells(line):
    """Split bordered plan rows, protecting complete code spans and JSON values.

    Free text may contain unmatched quotes, brackets or backticks. Those
    characters do not hide a later column separator.
    """
    cells = []
    start = 0
    cursor = 0
    while token := _PLAN_TOKEN.search(line, cursor):
        value = token.group()
        cursor = token.end()
        if value == "|":
            cells.append(line[start:token.start()].strip())
            start = cursor
        elif value.startswith("`"):
            close = re.search(rf"(?<!`){value}(?!`)", line[cursor:])
            if close:
                cursor += close.end()
        else:
            try:
                _, cursor = _JSON_VALUE.raw_decode(line, token.start())
            except (ValueError, RecursionError):
                continue  # prose or incomplete JSON; later pipes still delimit columns
    # Each delimiter ends a cell; the first delimiter opens the bordered row.
    return cells[1:]


def _data_rows(lines, first_heading, width):
    for line in lines:
        if line.startswith("|"):
            cells = plan_table_cells(line)
            if (len(cells) >= width and cells[0] != first_heading
                    and not all(set(cell) <= {"-", " "} for cell in cells)):
                yield cells


def gate_status(text):
    lines = _section_lines(text, "## Gate 状态跟踪", prefix=True)
    keys = ("gate", "transition", "status", "date", "evidence")
    return [dict(zip(keys, row)) for row in _data_rows(lines, "Gate", len(keys))]


def overview_from_lines(lines):
    keys = ("project", "current_stage", "total", "completed", "blocked", "risks",
            "latest_gate", "latest_retro")
    for row in _data_rows(lines, "项目", len(keys)):
        return dict(zip(keys, row))
    return {}


def overview(text):
    return overview_from_lines(_section_lines(text, "## 项目总览"))


def is_evidence_id(cell):
    return re.match(r"^(?:EVD-\d+|REVIEW-[A-Z]+-\d+)", cell) is not None


# The two readings intentionally disagree on some historical rows. Offsets in
# this scan refer to the original line, including its surrounding whitespace.
_LedgerScan = namedtuple(
    "_LedgerScan",
    "line code_span_cells readback_parts readback_cells consistent events both_hide "
    "depth in_string in_code_span code_only_in_span unclosed cell_ranges code_ends",
)
_Separator = namedtuple("_Separator", "kind offset sources")
_SharedPipe = namedtuple("_SharedPipe", "offset code_open readback_sources")


def _collect_openers(sources, positions):
    # The immutable bracket chain is shared by all pipes at a given depth.
    # Visiting an opener once includes all its ancestors, even on deeply
    # nested inputs with many hidden separators.
    bracket, quote, backtick = sources
    while bracket and bracket[0] not in positions:
        position, bracket = bracket
        positions.add(position)
    positions.update(p for p in (quote, backtick) if p is not None)


def scan_ledger_row(line):
    """Read one physical ledger row using both historical separator grammars."""
    stripped = line.strip()
    bordered = stripped.startswith("|")
    first = len(line) - len(line.lstrip()) + 1
    last = len(line.rstrip()) - int(stripped.endswith("|"))
    cell_start = first
    cell_ranges = []
    parts = []
    part_start = 0
    bracket = None
    depth = 0
    quote = readback_code = cell_code = None
    escaped = False
    events = []
    both_hide = []
    code_ends = {}

    for offset, ch in enumerate(line):
        if ch not in '`"|{}[]\\\\':
            escaped = False
            continue
        inside = bordered and first <= offset < last
        if inside and ch == "`":
            if cell_code is None:
                cell_code = offset
            else:
                code_ends[cell_code] = offset
                cell_code = None

        # In the read-back grammar a quote inside code is literal, whereas
        # brackets inside code still change the depth. Closing brackets need
        # not match the kind of the opener (the previous reader used a count).
        if ch == "`" and quote is None:
            readback_code = offset if readback_code is None else None
        elif quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quote = None
        elif ch == '"' and readback_code is None:
            quote = offset
        elif ch in "{[":
            bracket = (offset, bracket)
            depth += 1
        elif ch in "}]" and bracket:
            bracket = bracket[1]
            depth -= 1

        if ch != "|":
            continue
        readback_splits = bracket is None and quote is None and readback_code is None
        if readback_splits:
            parts.append(line[part_start:offset])
            part_start = offset + 1
        if inside:
            if cell_code is None:
                cell_ranges.append((cell_start, offset))
                cell_start = offset + 1
                if not readback_splits:
                    sources = (bracket, quote, readback_code)
                    events.append(_Separator("readback_swallows", offset, sources))
            elif readback_splits:
                events.append(_Separator("code_span_swallows", offset, (None, None, cell_code)))
            else:
                sources = (bracket, quote, readback_code)
                both_hide.append(_SharedPipe(offset, cell_code, sources))
        elif bordered and offset == last and not readback_splits:
            sources = (bracket, quote, readback_code)
            events.append(_Separator("border_swallowed", offset, sources))

    if bordered:
        cell_ranges.append((cell_start, last))
    code_cells = [line[start:end].strip() for start, end in cell_ranges]
    parts.append(line[part_start:])
    readback_cells = [part.strip() for part in parts]
    if readback_cells and not readback_cells[0]:
        del readback_cells[0]
    if readback_cells and not readback_cells[-1]:
        readback_cells.pop()
    openers = set()
    _collect_openers((bracket, quote, readback_code), openers)
    return _LedgerScan(
        line, code_cells, parts, readback_cells, code_cells == readback_cells,
        events, both_hide, depth, quote is not None, readback_code is not None,
        cell_code is not None, tuple(sorted(openers)), cell_ranges, code_ends,
    )


def _disagreement_category(scan, expected, readback_hidden, code_hidden, border):
    if readback_hidden and code_hidden:
        return "both_directions"
    if readback_hidden:
        return "readback_to_border" if border else "paired_readback"
    if code_hidden:
        return "code_span_hides"
    width = len(scan.code_span_cells)
    if expected is not None and width < expected and scan.both_hide:
        return "shared_code_span"
    if border:
        # Without a family width a closed inline span cannot identify an
        # original caller boundary. An open span hiding an interior pipe can.
        if expected is None and any(p.code_open not in scan.code_ends for p in scan.both_hide):
            return "shared_code_span"
        return "swallowed_border"
    if expected is not None and width > expected:
        return "extra_columns"
    if not scan.consistent or (expected is not None and width < expected):
        return "missing_columns"
    return None


def _cell_location(scan, position, column_names):
    for index, (start, end) in enumerate(scan.cell_ranges, 1):
        if start <= position < end:
            break
    else:
        return None
    cell = scan.code_span_cells[index - 1]
    leading = len(scan.line[start:end]) - len(scan.line[start:end].lstrip())
    offset = position - start - leading
    char = scan.line[position]
    # Treat each escaped control as a unit when clipping the visible context.
    def visible(ch):
        return ch if ch.isprintable() else ascii(ch)[1:-1]

    left = [visible(ch) for ch in cell[max(0, offset - 12):offset]]
    right = [visible(ch) for ch in cell[offset + 1:offset + 13]]
    cut_left = offset > 12
    cut_right = len(cell) - offset - 1 > 12
    while True:
        before = ("…" if cut_left else "") + "".join(left)
        after = "".join(right) + ("…" if cut_right else "")
        context = before + visible(char) + after
        if len(context) <= 32:
            break
        if len(before) >= len(after):
            left.pop(0)
            cut_left = True
        else:
            right.pop()
            cut_right = True
    entry = {"index": index, "char": char, "codepoint": f"U+{ord(char):04X}",
             "offset": offset, "context": context}
    if column_names and index <= len(column_names):
        entry["column"] = column_names[index - 1]
    return entry


def describe_row_disagreement(scan, *, column_names=None, expected_columns=None):
    """Describe observable separator differences without re-parsing the row."""
    c, j = len(scan.code_span_cells), len(scan.readback_cells)
    readback_hidden = sum(e.kind == "readback_swallows" for e in scan.events)
    code_hidden = sum(e.kind == "code_span_swallows" for e in scan.events)
    border = any(e.kind == "border_swallowed" for e in scan.events)
    category = _disagreement_category(scan, expected_columns, readback_hidden, code_hidden, border)
    positions = set()
    for event in scan.events:
        if event.kind != "border_swallowed":
            _collect_openers(event.sources, positions)
    if border:
        positions.add(scan.unclosed[0])
    if category == "shared_code_span":
        hidden_by_span = defaultdict(int)
        for pipe in scan.both_hide:
            hidden_by_span[pipe.code_open] += 1
        for start, count in hidden_by_span.items():
            if expected_columns is None:
                implicated = start not in scan.code_ends
            else:
                # Only identify a particular span when the other hidden pipes
                # cannot account for the observed shortage of columns.
                implicated = len(scan.both_hide) - count < expected_columns - c
            if implicated:
                positions.add(start)
                if start in scan.code_ends:
                    positions.add(scan.code_ends[start])
    locations = [_cell_location(scan, position, column_names) for position in sorted(positions)[:8]]
    state_name = {"{": "brace", "[": "bracket", '"': "quote", "`": "backtick"}
    different = [i for i, (a, b) in enumerate(zip(scan.code_span_cells, scan.readback_cells), 1) if a != b]
    return {
        "category": category,
        "cause_key": "row_split_disagreement" if not scan.consistent else "separator_count_mismatch",
        "expected_columns": expected_columns, "separator_count": c, "readback_count": j,
        "shorter_view": "readback" if j < c else "code_span" if c < j else "equal",
        "hidden_separators": readback_hidden, "code_span_hidden_separators": code_hidden,
        "border_swallowed": border, "differing_cells": different[:8] if c == j else [],
        "open_state": state_name[scan.line[scan.unclosed[0]]] if scan.unclosed else None,
        "cells": [entry for entry in locations if entry is not None],
    }


def markdown_table_cells(line):
    """Return the code-span reading of a ledger row."""
    return scan_ledger_row(line).code_span_cells


def count_evidence_rows(evidence_text):
    count = 0
    for line in evidence_text.splitlines():
        cells = markdown_table_cells(line)
        if cells and is_evidence_id(cells[0]):
            count += 1
    return count


def split_governance_table_row(line):
    return scan_ledger_row(line).readback_parts


def governance_table_cells(line):
    return scan_ledger_row(line).readback_cells
