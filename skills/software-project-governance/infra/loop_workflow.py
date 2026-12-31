"""Native work-unit intake, execution and evidence-bound gate decisions."""

import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path

import loop_admission
import loop_engine
import loop_event_log
import loop_paro_engine
import loop_revalidation
from checks.flow_unit_runtime_v2 import missing_runtime_issue, validate_native_loop_payload
from loop_gate_processor import _map_result, process_gate_result


from governance_store import is_task_id

UNIT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}\Z")
REVIEW_ID = re.compile(r"REVIEW-([A-Za-z0-9][A-Za-z0-9_.-]*)-R(\d+)(?:-([A-Z0-9-]+))?\Z")
TIERS = ("setup", "inner", "middle", "outer")
_VERIFY_DEFAULT_TIMEOUT_SECONDS = 1800
_VERIFY_LONG_RUNNING_DISCLOSURE_SECONDS = 120
_OPEN_UNIT_STATUSES = ("active", "dormant")
#: What the record-only road is, said where a review refuses to bind a gate
#: (REL-108 S6 row 1: the remedy must not read like "the review is bound now").
_RECORD_ONLY_CONSEQUENCE = (
    "--record-only (without --gate) registers an independent receipt only: "
    "it binds no gate, consumes no gate attempt, and registers a RECHECK "
    "obligation only when the verdict is NEEDS_CHANGE")


def runtime_path(root):
    return Path(root) / ".governance" / "flow-unit-runtime.json"


def _payload(path):
    if not path.exists():
        if issue := missing_runtime_issue(path):
            raise ValueError(issue)
        return {
            "origin": "native-loop", "schema_version": "2.0",
            "runtime_scope": "loop-engineering-runtime", "runtime_contract": "loop-runtime-contract/v2",
            "workflow_model": "loop-engineering", "contract_source": "loop-runtime-contract-v2",
            "flow_units": [],
        }
    state = json.loads(path.read_text(encoding="utf-8"))
    issues = validate_native_loop_payload(state)
    if issues:
        raise ValueError("; ".join(issues))
    return state


class _LoopDiagnostic(ValueError):
    """An actionable loop error. Shared Python callers retain the original message."""

    def __init__(self, code, cause_key, message, remedy, details=None):
        super().__init__(message)
        self.code = code
        self.cause_key = cause_key
        self.remedy = remedy
        self.details = details or {}


def _unknown_unit(unit_id):
    return _LoopDiagnostic("command_refused", "unknown_unit", f"unknown work unit: {unit_id}",
                         "Use loop status --json to find the registered work unit, then retry with its ID.")


def _unit(state, unit_id):
    for unit in state["flow_units"]:
        if unit["flow_unit_id"] == unit_id:
            return unit
    raise _unknown_unit(unit_id)


def _assert_open(unit, root=None):
    """Refuse closed work. With a project root, a registered-but-unconsumed
    G9 release review names itself as the remedy (FIX-661); the status command
    and this gate envelope use the same helper text verbatim."""
    if unit["runtime_status"] != "active" or unit["gate_state"]["status"] == "passed":
        unit_id = unit["flow_unit_id"]
        remedy = f"Run loop status --unit {unit_id} --json and follow its next_action."
        if root is not None:
            from governance_readers import release_review_next_action

            action, _ = release_review_next_action(root, unit)
            if action:
                remedy = action
        raise _LoopDiagnostic("command_refused", "unit_not_open",
                            f"{unit_id} is {unit['runtime_status']}, gate {unit['gate_state']['status']}",
                            remedy)


def _pending_recheck(unit):
    return unit["runtime_status"] == "dormant" and bool(unit.get("recheck"))


def _pending_release_review(unit):
    from loop_alignment import _is_protected

    return _pending_recheck(unit) and _is_protected(unit, unit["gate_state"]["gate_id"])


def _require_dependencies(root, state, unit):
    if waiting := _unfinished(root, state, unit):
        raise ValueError(f"unresolved dependencies: {', '.join(waiting)}")


def _admit(path, unit, *, reopening=None):
    if _pending_recheck(unit):
        from loop_alignment import activate_recheck
        return activate_recheck(path, unit, for_work=True, reopening=reopening)
    if unit["runtime_status"] != "dormant":
        return unit
    _require_dependencies(path.parent.parent, _payload(path), unit)
    unit_id = unit["flow_unit_id"]
    decision = loop_admission.check_admission(unit_id, runtime_file=path, log_path=path.with_name("loop-event-log.jsonl"))
    if not decision.admitted:
        raise ValueError(decision.reason)
    outcome = loop_paro_engine.activate_unit(unit_id, runtime_file=path, tier=unit["entry_tier"],
                                            fuse_max_rounds=unit["loop_state"]["fuse"]["max_rounds"],
                                            event_log=True, actor="admission")
    if not outcome.success:
        raise ValueError(outcome.reason)
    return outcome.unit


def _validate_gate(gate, tier):
    registry, issues = loop_engine.load_loop_registry()
    if issues:
        raise ValueError("; ".join(issues))
    path = registry["iteration_paths"][tier]
    gate = gate or path[0]
    semantics = loop_engine.get_loop_gate_semantics(gate)
    if not semantics or not (
        gate in path or gate in registry["optional_entry_gates"].get(tier, [])
    ):
        raise ValueError(f"{gate} does not belong to the {tier} loop")
    return gate


def _unfinished(root, state, unit, children=False, *, published_scan=None):
    """Check the exit receipts being consumed, including their prerequisites."""
    from checks.loop_receipts import verify_attempt
    from loop_alignment import acceptance_successors
    units = {u["flow_unit_id"]: u for u in state["flow_units"]}
    successors = acceptance_successors(state["flow_units"])
    child_ids = {}
    for u in units.values():
        child_ids.setdefault(u.get("parent_unit_id"), []).append(u["flow_unit_id"])
    def verify_receipt(required, history):
        verify_attempt(Path(root), required, history[-1], len(history) - 1, published_scan=published_scan)

    def verify_exit(required):
        if issue := loop_revalidation.exit_issue(
                root, required, loop_revalidation.owner_for(state, required), prerequisites=False):
            raise ValueError(issue)

    return _dependency_waits(unit, units, successors, child_ids, verify_receipt, verify_exit, children=children)


def _dependency_waits(unit, units, successors, child_ids, verify_receipt, verify_exit, *, children=False):
    """Follow the same receipt lineage with live writer checks or this reader's verified facts."""
    pending = list(unit["dependencies"])
    if children:
        pending.extend(child_ids.get(unit["flow_unit_id"], ()))
    seen = set()
    waiting = set()
    while pending:
        uid = pending.pop()
        if uid in seen:
            continue
        seen.add(uid)
        required = units[uid]
        if required["runtime_status"] != "completed":
            waiting.add(uid)
            continue
        history = required["gate_history"]
        try:
            verify_receipt(required, history)
            historical = uid == unit.get("continues_contract") and unit.get("previous_evidence_ref") == history[-1]["evidence_ref"]
            if uid == unit.get("continues_scope") or uid in successors:
                historical = True
                if uid not in (unit.get("continues_scope"), unit.get("continues_contract")):
                    pending.extend(successors.get(uid, []))
            if not historical:
                verify_exit(required)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise ValueError(f"{uid}: completion evidence unavailable: {exc}") from exc
        pending.extend(required["dependencies"])
        pending.extend(child_ids.get(uid, ()))
    return sorted(waiting)


def _triage_intake(root, task):
    """Read the immutable intake belonging to this task, when it has one."""
    if not is_task_id(task):
        return {}
    from change_triage import DEMAND_SOURCES, TRIAGE_SCHEMA_VERSION
    from delivery_acceptance import _json_object, _project_path, _regular_stat

    try:
        path = _project_path(Path(root), f".governance/change-triage/{task}.json")
    except FileNotFoundError:
        return {}
    _regular_stat(path)
    record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_json_object)
    if (not isinstance(record, dict) or record.get("task_id") != task
            or type(record.get("schema_version")) is not int or record["schema_version"] != TRIAGE_SCHEMA_VERSION):
        raise ValueError(f"{path}: incompatible triage record for {task}")
    if not isinstance(record.get("acceptance", ""), str):
        raise ValueError(f"{path}: intake acceptance must be text")
    if "demand_source" in record and record["demand_source"] not in DEMAND_SOURCES:
        raise ValueError(f"{path}: unknown intake demand source")
    basis = record.get("demand_basis", "")
    if not isinstance(basis, str) or (record.get("demand_source") == "user-named" and not basis.strip()):
        raise ValueError(f"{path}: invalid basis for the registered demand")
    return record


def _intake_intent(task, intake, explicit, delivery_goal, goal, enclosing, previous):
    prior_art = intake.get("prior_art", [])
    if not isinstance(prior_art, list) or not all(isinstance(s, str) and s.strip() for s in prior_art):
        raise ValueError(f"invalid prior_art in intake for {task}")
    if explicit is not None:
        if not isinstance(explicit, str) or not explicit.strip():
            raise ValueError("intent must contain the original request")
        if delivery_goal and explicit != goal:
            raise ValueError("intent differs from the bound delivery goal")
        if not enclosing and intake.get("demand_basis"):
            if explicit != intake["demand_basis"]:
                raise ValueError("explicit intent differs from the registered root request")
            source = intake.get("demand_source") or "unspecified"
            return {"basis": explicit, "source": f"change-triage/{task}:{source}", "prior_art": prior_art}
        return {"basis": explicit, "source": "user", "prior_art": prior_art}
    if delivery_goal:
        # bind_delivery_unit supplies the original text from the goal bridge.
        return {"basis": goal, "source": "goal-bridge", "prior_art": prior_art}
    if intake.get("demand_basis") or prior_art:
        basis = intake.get("demand_basis") or f".governance/change-triage/{task}.json"
        source = intake.get("demand_source") or "unspecified"
        return {"basis": basis, "source": f"change-triage/{task}:{source}", "prior_art": prior_art}
    parent_intent = enclosing.get("intent")
    prior_intent = previous.get("intent")
    if parent_intent and prior_intent and parent_intent != prior_intent:
        raise ValueError("parent and previous unit have different intent; provide the applicable --intent")
    return parent_intent or prior_intent


def _check_archived_task(root, path, unit_id, task, *, shared, after, goal, acceptance, state=None,
                         defer_intake_error=False):
    """Return True only when the formal writer needs to reread a disputed intake under its locks."""
    if not is_task_id(task) or not os.path.lexists(path.parent / "archive"):
        return
    if state is None:
        state = _payload(path)
    for unit in state["flow_units"]:
        if unit["flow_unit_id"] == unit_id or (unit["task_id"] == task and
                (shared or unit["flow_unit_id"] == after)):
            return
    try:
        intake = _triage_intake(root, task)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # The intake writer fills this file in place. A direct writer can recheck it under its locks.
        if defer_intake_error:
            return True
        raise
    original = intake.get("loop_intake") or {}
    if not isinstance(original, dict):
        raise ValueError(f"{task}: invalid original intake declaration")
    if original and str(original.get("unit_id", "")).casefold() == unit_id.casefold():
        # The formal record owns this concrete unit. Its recovery checks also consult the cold row.
        return
    if original and (not goal or goal == original.get("goal")) and (
            not acceptance or acceptance == original.get("acceptance")):
        return
    from change_triage import _require_intake_row, archived_task_origin, planned_task_matches
    if not intake and unit_id.upper() == task:
        try:
            _require_intake_row(path.parent, task, None)
        except ValueError:
            # A cooperating writer can publish both originals after our first JSON read.
            # Only the locked generation can identify an orphan in that case.
            if defer_intake_error and _registration_locks_exist(path):
                return True
            raise
    origin = archived_task_origin(path.parent, task, skip_own_intake=bool(shared and not intake and unit_id.upper() != task))
    if not origin:
        return
    if (defer_intake_error and not intake and _registration_locks_exist(path)
            and os.path.lexists(path.parent / "change-triage" / (task + ".json"))):
        return True
    plan = path.parent / "plan-tracker.md"
    if plan.is_file() and planned_task_matches(plan.read_text(encoding="utf-8"), task, goal, acceptance):
        return
    raise ValueError(f"{task} already belongs to archived work in {origin}. Use a new task ID or resume the original task.")


def _existing_contract_remedy(state, unit):
    remedy = "Use loop start with another --unit ID for a different local goal or acceptance."
    owner = loop_revalidation.owner_for(state, unit)
    contract = owner.get("root_contract")
    if contract:
        from loop_alignment import authority_exit_remedy, authority_unspecified

        remedy += (f" To record counterevidence for the original criteria, use loop revise "
                   f"--unit {owner['flow_unit_id']} --evidence <revision-file>.")
        if not owner.get("acceptance_command"):
            if authority_unspecified(contract.get("authority")):
                remedy += " " + authority_exit_remedy(owner["flow_unit_id"])
            elif contract.get("authority"):
                remedy += (" To change those criteria, reference the designated authority's original response "
                           "in the revision evidence and supply its registered --decision <DEC-id>.")
    return remedy


def _contracts_match(recorded, declared):
    """FIX-679: compare root contracts after reading authority with its normalization."""
    from loop_alignment import authority_value

    def normalized(contract):
        if not isinstance(contract, dict):
            return contract
        return {**contract, "authority": authority_value(contract.get("authority"))}

    return normalized(recorded) == normalized(declared)


def _start_identity(unit_id, task, tier, gate, after=None, from_learning=None):
    if not UNIT_ID.fullmatch(unit_id) or (task and not UNIT_ID.fullmatch(task)) or tier not in TIERS:
        raise ValueError("invalid unit id or loop tier")
    entry_gate = _validate_gate(gate, tier)
    if from_learning is not None and not after:
        raise ValueError("--from-learning requires --after to identify its source unit")
    return dict(unit_id=unit_id, task=task or unit_id, tier=tier, gate=entry_gate, requested_gate=gate)


@contextmanager
def _start_transaction(root):
    """Hold the two native writer locks across contract verification, publication and activation."""
    path = runtime_path(root)
    with loop_event_log._cross_process_lock(path), loop_paro_engine._commit_lock(path):
        state = _payload(path)
        open_transaction = True

        def commit(unit, candidate):
            nonlocal open_transaction
            if not open_transaction:
                raise ValueError("the native intake transaction is closed")
            open_transaction = False
            if candidate is not None:
                _commit_start_locked(path, candidate, unit)
            return unit

        try:
            yield state, commit
        finally:
            open_transaction = False


def _registration_locks_exist(path):
    return path.with_name(path.name + ".lock").is_file() and path.with_suffix(".cas.lock").is_file()


def start(root, *, unit_id, goal, tier, gate=None, acceptance=None, parent=None, task=None,
          dependencies=(), release_version=None, release_reviewer=None, after=None, check_command=None,
          expect_output=None, delivery_goal=None, delivery_contract_sha256=None, dry_run=False,
          intent=None, from_learning=None, criteria=None, scope=(), product_goal=None, authority=None, scope_artifact=None,
          adopt_legacy=None, intent_source=None, explain_replay=False):
    """Declare exactly one unit. Replaying the same declaration preserves its progress."""
    from ledger_identifiers import control_character_refusal

    # Acceptance compares LF and CRLF as equivalent line endings. Keep the
    # original expected stdout in the contract and reject standalone CRs.
    output_text = expect_output.replace("\r\n", "\n") if isinstance(expect_output, str) else expect_output
    refusal = control_character_refusal(
        ("--goal", goal), ("--acceptance", acceptance), ("--intent", intent),
        ("--authority", authority), ("--criteria", criteria),
        ("--check-command", check_command), ("--expect-output", output_text),
        ("--candidate", scope_artifact), ("--intent-source", intent_source),
        ("--release-reviewer", release_reviewer))
    if refusal:
        raise refusal
    identity = _start_identity(unit_id, task, tier, gate, after, from_learning)
    path = runtime_path(root)
    ownership = dict(shared=task is not None, after=after, goal=goal, acceptance=acceptance)
    options = dict(**identity, goal=goal, acceptance=acceptance, parent=parent, dependencies=dependencies,
                   release_version=release_version, release_reviewer=release_reviewer, after=after,
                   check_command=check_command, expect_output=expect_output, delivery_goal=delivery_goal,
                   delivery_contract_sha256=delivery_contract_sha256, intent=intent, from_learning=from_learning,
                   criteria=criteria, scope=scope, product_goal=product_goal, authority=authority,
                   scope_artifact=scope_artifact, adopt_legacy=adopt_legacy, intent_source=intent_source,
                   explain_replay=explain_replay)
    state = _payload(path)
    retry_intake = _check_archived_task(root, path, unit_id, identity["task"], **ownership, state=state,
                                        defer_intake_error=not dry_run)
    if dry_run:
        unit, _ = _prepare_direct_start(root, state, options)
        return deepcopy(unit)
    if not _registration_locks_exist(path):
        _prepare_direct_start(root, state, options)
    with _start_transaction(root) as (state, commit):
        if retry_intake:
            _check_archived_task(root, path, unit_id, identity["task"], **ownership, state=state)
        return commit(*_prepare_direct_start(root, state, options))


def _original_unit_intake(root, uid, task, intake):
    """Find a formal declaration for the specific native ID, including library registrations."""
    from change_triage import TRIAGE_SUBDIR
    from delivery_acceptance import _project_path, _regular_stat
    gov = runtime_path(root).parent
    claims = []
    directory = gov / TRIAGE_SUBDIR
    if os.path.lexists(directory):
        _project_path(Path(root), directory.relative_to(root).as_posix())
        if not directory.is_dir():
            raise ValueError(f"expected intake directory: {directory}")
        for record_path in sorted(directory.glob("*.json")):
            owner = record_path.stem
            if not is_task_id(owner):
                continue
            if owner == task:
                record = intake
            elif owner == uid.upper():
                record = _triage_intake(root, owner)
            else:
                # An unrelated legacy record has no claim on this unit. Inspect its explicit unit identity only.
                try:
                    _regular_stat(_project_path(Path(root), record_path.relative_to(root).as_posix()))
                    raw = json.loads(record_path.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue
                original = raw.get("loop_intake") if isinstance(raw, dict) else None
                if not isinstance(original, dict) or str(original.get("unit_id", "")).casefold() != uid.casefold():
                    continue
                record = _triage_intake(root, owner)
            original = record.get("loop_intake")
            if original is not None and not isinstance(original, dict):
                raise ValueError(f"{record_path}: invalid original intake declaration")
            if original and str(original.get("unit_id", "")).casefold() == uid.casefold():
                claims.append(record)
    if len(claims) > 1:
        raise ValueError(f"{uid}: competing original intake records: {[r['task_id'] for r in claims]}")
    return claims[0] if claims else None


def _formal_start_options(task, declaration):
    if (not isinstance(declaration, dict)
            or set(declaration) - {"unit_id", "goal", "acceptance", "tier", "gate", "parent", "dependencies",
                                   "authority"}
            or not all(isinstance(declaration.get(k), str) for k in ("unit_id", "goal", "acceptance", "tier"))
            or any(declaration.get(k) is not None and not isinstance(declaration[k], str)
                   for k in ("gate", "parent", "authority"))
            or not isinstance(declaration.get("dependencies", []), list)
            or not all(isinstance(ref, str) and ref for ref in declaration.get("dependencies", []))):
        raise ValueError(f"{task}: invalid original intake declaration")
    identity = _start_identity(declaration["unit_id"], task, declaration["tier"], declaration.get("gate"))
    return {**declaration, **identity}


def _prepare_direct_start(root, state, options):
    intake = _triage_intake(root, options["task"])
    uid = options["unit_id"]
    task = uid.upper()
    gov = runtime_path(root).parent
    from change_triage import _require_intake_row, TRIAGE_SUBDIR
    existing = next((u for u in state["flow_units"] if u["flow_unit_id"].casefold() == uid.casefold()), None)
    record = _original_unit_intake(root, uid, options["task"], intake)
    directory = gov / TRIAGE_SUBDIR
    if record:
        _require_intake_row(gov, record["task_id"], record)
        if not existing:
            raise ValueError(f"{uid} belongs to original intake {record['task_id']}; retry the original change-triage to recover it")
        if record["task_id"] != options["task"]:
            raise ValueError(f"{uid}: original intake belongs to {record['task_id']}")
        # The caller's current contract and the independently saved original must both describe this unit.
        _prepare_start(root, state, record, **_formal_start_options(record["task_id"], record["loop_intake"]))
    if not existing and is_task_id(task) and not os.path.lexists(directory / (task + ".json")):
        _require_intake_row(gov, task, None)
    return _prepare_start(root, state, intake, **options)


def _dependency_definition(root, state, unit_id, declarations, previous, existing, intake):
    """Resolve a new declaration or reproduce the original binding exactly."""
    from checks.flow_unit_runtime_v2 import frozen_dependency_edges

    declared = list(dict.fromkeys(declarations))
    by_id = {u["flow_unit_id"]: u for u in state["flow_units"]}
    registered = intake.get("loop_intake") or {}
    formal = registered.get("unit_id") == unit_id
    if formal and intake.get("depends_on", []) != registered.get("dependencies", []):
        raise ValueError(f"{unit_id}: intake depends_on differs from loop_intake.dependencies")

    def different_contract():
        raise _LoopDiagnostic("unit_already_exists", "different_contract",
                              f"unit {unit_id} already exists with a different contract",
                              _existing_contract_remedy(state, existing) if existing else
                              "Retry change-triage with the original dependency declaration.")

    original = None
    if existing:
        if "dependency_bindings" in existing:
            original = existing["declared_dependencies"]
        if formal and ("dependency_bindings" in intake) != ("dependency_bindings" in existing):
            raise ValueError(f"{unit_id}: intake and native dependency_bindings differ")
    if formal:
        if existing and existing.get("dependency_bindings") != intake.get("dependency_bindings"):
            raise ValueError(f"{unit_id}: intake and native dependency_bindings differ")
        original = registered.get("dependencies", [])
    if original is not None and declared != original:
        different_contract()
    if existing or formal:
        source = existing if existing else intake
        if "dependency_bindings" in source:
            bindings = source["dependency_bindings"]
            edges = frozen_dependency_edges(declared, bindings, by_id, previous)
            return dict(dependencies=edges, declared_dependencies=declared, dependency_bindings=bindings)
        # Original declarations without a binding consist of concrete unit IDs.
        edges = list(dict.fromkeys([*declared, *([previous] if previous else [])]))
        if existing and edges != existing.get("dependencies"):
            different_contract()
        return {"dependencies": edges}

    bindings = []
    edges = []
    expanded = False
    for ref in declared:
        if ref == unit_id:
            raise ValueError(f"cyclic child/dependency waits: {unit_id} -> {ref}")
        if ref in by_id:
            kind, members = "unit", [ref]
        else:
            members = sorted(uid for uid, unit in by_id.items() if unit["task_id"] == ref)
            if not members:
                from change_triage import _archive_completed_ids, _dependency_without_unit, parse_task_dependencies
                gov = runtime_path(root).parent
                plan = gov / "plan-tracker.md"
                live = {t.task_id for t in parse_task_dependencies(plan.read_text(encoding="utf-8"))} if plan.is_file() else set()
                failure = _dependency_without_unit([ref], (), live, _archive_completed_ids(gov, plan_path=plan))
                raise _LoopDiagnostic(failure["code"], failure["details"]["cause_key"], failure["cause"],
                                      failure["remedy"], failure["details"])
            kind, expanded = "task", True
        bindings.append({"reference": ref, "kind": kind, "unit_ids": members})
        edges.extend(members)
    if previous:
        edges.append(previous)
    result = {"dependencies": list(dict.fromkeys(edges))}
    if expanded:
        result.update(declared_dependencies=declared, dependency_bindings=bindings)
    return result


def _validate_new_unit_text(unit, candidate):
    """Check effective text for a new unit without revalidating its history."""
    if candidate is None:
        return
    from ledger_identifiers import control_character_refusal

    contract = unit.get("root_contract") or {}
    intent = unit.get("intent") or {}
    refusal = control_character_refusal(
        ("goal", unit["goal"]), ("acceptance", unit["acceptance"]),
        ("root_contract.criteria", contract.get("criteria")),
        ("root_contract.authority", contract.get("authority")),
        ("intent.basis", intent.get("basis")),
        ("intent.source", intent.get("source")),
        ("intent.prior_art", intent.get("prior_art")),
        ("root_contract.intent", contract.get("intent")),
        ("root_contract.source", contract.get("source")))
    if refusal:
        raise refusal


def _prepare_start(root, state, intake, *, unit_id, task, tier, gate, requested_gate, goal, acceptance, parent=None,
                   dependencies=(), release_version=None, release_reviewer=None, after=None, check_command=None,
                   expect_output=None, delivery_goal=None, delivery_contract_sha256=None, intent=None,
                   from_learning=None, criteria=None, scope=(), product_goal=None, authority=None,
                   scope_artifact=None, adopt_legacy=None, intent_source=None, explain_replay=False, validate_new_text=True):
    """Return the unit and optional replacement runtime. Leave the source snapshot intact."""
    previous = _unit(state, after) if after else {}
    continuing_child = previous.get("parent_unit_id") and not from_learning
    if continuing_child:
        from loop_alignment import continue_child
        parent, scope, scope_artifact, gate, acceptance, check_command, expect_output = continue_child(
            previous, parent=parent, scope=scope, candidate=scope_artifact, tier=tier, gate=requested_gate,
            acceptance=acceptance or intake.get("acceptance"), command=check_command, expected=expect_output)
    enclosing = _unit(state, parent) if parent else {}
    if after:
        if previous["runtime_status"] != "completed":
            raise ValueError("the previous iteration must have completed with evidence")
    if from_learning is not None:
        from loop_learning import opportunity
        selected = opportunity(root, previous, from_learning)
        if ((goal is not None and goal != selected["action"]) or
                (acceptance is not None and acceptance != selected["validation"])):
            raise ValueError("goal and acceptance must match the selected opportunity")
        if intake.get("acceptance") and intake["acceptance"] != selected["validation"]:
            raise ValueError(f"opportunity validation differs from the registered acceptance for {task}")
        goal, acceptance = selected["action"], selected["validation"]
    else:
        goal = goal or previous.get("goal")
        acceptance = acceptance or intake.get("acceptance") or previous.get("acceptance")
    if not isinstance(goal, str) or not goal.strip() or not isinstance(acceptance, str) or not acceptance.strip():
        raise _LoopDiagnostic("command_refused", "incomplete_contract",
                            "a goal and verifiable acceptance condition are required",
                            f'按 `cause` 补全契约后重试：loop start --unit {unit_id} --tier {tier} '
                            '--goal "<目标>" --acceptance "<可验证条件>"')
    if release_version and (tier != "middle" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release_version)):
        raise ValueError("release certification requires a middle unit and X.Y.Z version")
    if release_reviewer and not release_version:
        raise ValueError("a release reviewer requires a versioned release unit")
    if release_version:
        release_reviewer = release_reviewer or "Release Reviewer"
    if check_command is not None or expect_output is not None:
        if (tier != "inner" or gate != "G6" or not isinstance(check_command, list) or not check_command
                or not all(isinstance(a, str) and a for a in check_command)
                or not isinstance(expect_output, str) or not expect_output.strip()):
            raise ValueError("command acceptance requires inner/G6, a JSON argument array and expected output")
    delivery_hash = None
    if delivery_goal:
        from delivery_acceptance import contract_for_goal
        if delivery_goal != task or gate != "G9" or release_version:
            raise ValueError("goal acceptance requires its own G9 delivery unit")
        delivery_hash = contract_for_goal(Path(root), delivery_goal)["contract_sha256"]
    if delivery_contract_sha256 and delivery_hash != delivery_contract_sha256:
        raise ValueError("the original goal contract changed during intake")
    existing_unit = next((u for u in state["flow_units"] if u["flow_unit_id"].casefold() == unit_id.casefold()), {})
    definition = {
        "flow_unit_id": unit_id, "goal": goal, "acceptance": acceptance,
        "parent_unit_id": parent, "task_id": task,
        **_dependency_definition(root, state, unit_id, dependencies, after, existing_unit, intake),
        "release_version": release_version, "release_reviewer": release_reviewer, "previous_unit_id": after,
        "acceptance_command": check_command, "expected_output": expect_output,
        "delivery_goal": delivery_goal, "delivery_contract_sha256": delivery_hash,
    }
    if after:
        definition["previous_evidence_ref"] = previous["gate_history"][-1]["evidence_ref"]
    if continuing_child:
        definition["continues_scope"] = after
    if from_learning is not None:
        definition["source_learning"] = from_learning
    context = _intake_intent(task, intake, intent, delivery_goal, goal, enclosing, previous)
    from loop_alignment import authority_unspecified, authority_value, declaration
    if product_goal and (tier != "middle" or (delivery_goal and product_goal != delivery_goal)):
        raise ValueError("a product contract requires its own middle delivery or release")
    if criteria and not (product_goal or delivery_goal):
        product_goal = unit_id
        if tier != "middle":
            raise ValueError("a multi-criterion product requires a middle delivery")
    if previous and not parent and not from_learning and previous.get("product_goal"):
        following = next((u["flow_unit_id"] for u in state["flow_units"]
                          if u.get("continues_contract") == after and u["flow_unit_id"] != unit_id), None)
        if following:
            raise ValueError(f"{after} already continues in {following}; resume that product unit")
        owner = loop_revalidation.owner_for(state, previous)
        frozen = owner["root_contract"]
        if (tier != "middle" or product_goal not in (None, previous["product_goal"])
                or criteria not in (None, loop_revalidation.current_criteria(owner))
                or acceptance != previous["acceptance"] or intent not in (None, frozen["intent"])
                or (authority is not None and (not isinstance(authority, str)
                    or authority_value(authority) != authority_value(frozen.get("authority"))))
                or scope or scope_artifact):
            raise ValueError("continue the frozen product contract or explicitly start a separately authorized goal")
        definition.update(continues_contract=after, product_goal=previous["product_goal"],
                          product_contract_sha256=previous["product_contract_sha256"])
    elif (not existing_unit or any(k in existing_unit for k in ("root_contract", "criterion_scope"))
            or criteria is not None or scope or product_goal
            or (authority is not None and not authority_unspecified(authority))
            or scope_artifact or adopt_legacy or intent_source):
        definition.update(declaration(root, definition, context, intake, criteria, scope, enclosing,
                          {u["flow_unit_id"]: u for u in state["flow_units"]}, product_goal or delivery_goal, authority, scope_artifact))
    if adopt_legacy or intent_source:
        from loop_alignment import adopt
        adopt(root, definition, _unit(state, adopt_legacy), intent, intent_source)
    for existing in state["flow_units"]:
        if existing["flow_unit_id"].casefold() == unit_id.casefold():
            if (not _contracts_match(existing.get("root_contract"), definition.get("root_contract"))
                    or any(existing.get(k) != v for k, v in definition.items() if k != "root_contract")
                    or existing.get("source_learning") != from_learning
                    or (("intent" in existing or intent is not None) and existing.get("intent") != context)
                    or existing.get("entry_gate") != gate or existing.get("entry_tier") != tier):
                raise _LoopDiagnostic(
                    "unit_already_exists", "different_contract",
                    f"unit {unit_id} already exists with a different contract",
                    _existing_contract_remedy(state, existing))
            if after:
                _unfinished(root, state, existing)
            if explain_replay:
                unit_name = existing["flow_unit_id"]
                return dict(existing, note="unit_already_exists",
                            remedy=f"Continue with loop status --unit {unit_name} --json and follow "
                                   f"next_action (loop step when indicated). "
                                   + _existing_contract_remedy(state, existing)), None
            return existing, None
    if context:
        definition["intent"] = context
    if parent:
        _assert_open(enclosing)
        ranks = {"outer": 2, "middle": 1, "inner": 0}
        parent_tier = enclosing["loop_state"]["active_loop_tier"]
        if (tier != parent_tier and
                (tier == "setup" or parent_tier == "setup" or ranks[tier] > ranks[parent_tier])):
            raise ValueError(f"{tier} cannot be nested in {parent_tier}")
    if gate == "G1" and (parent or any(u["entry_gate"] == "G1" for u in state["flow_units"])):
        raise ValueError("G1 is the one-time initiation decision")
    for dependency in definition["dependencies"]:
        _unit(state, dependency)
    unit = loop_engine.activate_loop_state({
        **definition, "entry_gate": gate, "entry_tier": tier,
        "blockers": [], "runtime_status": "active",
        "gate_state": {"gate_id": gate, "status": "pending", "last_result": None, "evidence_refs": []},
    }, tier)
    if unit["loop_state"]["fuse"]["tripped"]:
        raise ValueError(f"missing {tier} loop policy")
    if _unfinished(root, state, unit):
        unit["runtime_status"] = "dormant"
        unit["loop_state"]["active_loop"] = False
    else:
        unit["loop_state"]["cas_version"] = 0
    candidate = {**state, "flow_units": [*state["flow_units"], unit]}
    issues = validate_native_loop_payload(candidate)
    if issues:
        raise ValueError("; ".join(issues))
    if validate_new_text:
        _validate_new_unit_text(unit, candidate)
    return unit, candidate


def _commit_start_locked(path, candidate, unit):
    """Publish a new registration while the caller holds the runtime and CAS locks."""
    loop_paro_engine._atomic_replace_bytes(path, loop_paro_engine._serialize(candidate))
    if unit["runtime_status"] != "dormant":
        event = loop_event_log.build_event(
            unit["flow_unit_id"], "phase_enter", cas_version=0, from_version=None, actor="intake",
            to_phase="plan", tier=unit["entry_tier"], gate_id=unit["entry_gate"])
        loop_event_log.append_event(event, log_path=path.with_name("loop-event-log.jsonl"))


_ARCHIVE_REF_ITEM = re.compile(
    r"refs\[(?P<kind>[^:\]]+):(?P<value>[^=\]]+)(?:=(?P<state>[^\]]*))?\]")
_ARCHIVE_CONCLUSION_FAILURES = (
    "fail", "失败", "不通过", "未通过", "blocked", "rejected", "拒绝", "❌")

#: The archive evidence stop point applies only to release units STARTED on or
#: after this date (addendum G-11).  Filled at candidate freeze with the
#: release date as a plain ``datetime.date`` — never a string or a
#: ``datetime`` — the same day the K-chain constant
#: ``PATH_RECORD_EFFECTIVE_DATE`` records (``infra/checks/review_fuse.py``,
#: ``date(2026, 12, 28)``: this release's day, re-pinned at the candidate
#: re-freeze (C4, the night of 2026-12-27) from C3's value, 12-27, the
#: earliest possible release day then, because C3 was not released).  The
#: date MUST EQUAL the actual release day: a release unit started by the older
#: procedure on or after the effective date cannot have the archive evidence
#: row this stop demands, so a date set too early would JUDGE it as missing
#: evidence instead of disclosing the stop as not applicable.  If the release
#: day changes, the two constants move together — to the actual release day —
#: and the readings and the review binding are re-taken on the changed tree
#: before the release.  A release unit started BEFORE this date is NOT
#: APPLICABLE to the stop and the callers disclose that (a historical unit
#: that completed under an older procedure must not be blocked by an evidence
#: row it could not have written); while the date was unset (pre-freeze)
#: every unit was not applicable and disclosed the same way.  The disclosures
#: degrade a mis-typed value to an INFO line instead of aborting (review R17
#: N-2); ``test_effective_date_constant_is_empty_or_a_date`` pins the type.
ARCHIVE_EVIDENCE_EFFECTIVE_DATE = date(2026, 12, 28)


def _release_unit_started_on(root, unit_id):
    """The unit's start date from the loop event log (earliest event), or None.

    The runtime ledger itself carries no per-unit timestamp, so the structured
    loop event log is the reliable source; the existing tolerant reader
    (``loop_event_log.read_events``, which never raises) supplies the unit's
    events.  A missing/unreadable log or no event for the unit returns None
    and the stop becomes not applicable (disclosed by the callers, never a
    silent pass).

    A timestamp without an offset is read as UTC: the product writer emits
    ``…Z``, so a naive stamp comes from another writer and comparing it with
    an aware one would raise TypeError (review R17 N-1).  A comparison that
    still raises TypeError skips that row instead of aborting the release
    gate or the daily check.  The returned date is the UTC date (review R19
    N-2).
    """
    if not isinstance(unit_id, str) or not unit_id:
        return None
    log_path = Path(root) / ".governance" / "loop-event-log.jsonl"
    earliest = None
    for event in loop_event_log.read_events(log_path=log_path, unit_id=unit_id):
        stamp = event.get("timestamp")
        if not isinstance(stamp, str) or not stamp:
            continue
        try:
            moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        try:
            if earliest is None or moment < earliest:
                earliest = moment
        except TypeError:
            continue
    # Review R19 N-2: the start date is the UTC date — a timestamp's own
    # offset must not shift the day around the effective date.
    return (earliest.astimezone(timezone.utc).date()
            if earliest is not None else None)


def archive_stop_applicability(root, unit):
    """Read-only applicability of the archive evidence stop point.

    Returns ``(True, "")`` when :func:`_archive_evidence_issue` must judge the
    unit, or ``(False, reason)`` when it must not — with the reason callers
    disclose (review R14 must-fix 1: a skipped release step is never silent).
    The four not-applicable cases are:

      * the project keeps no ``.governance/archive`` directory (DEC-639: a
        step the project never uses is not an unconditional blocker);
      * the effective date is not filled in yet (pre-freeze — addendum G-11);
      * the unit's start time cannot be read from the loop event log (missing
        or unreadable log, no event for the unit, unparseable timestamp);
      * the unit started before the effective date (a historical unit cannot
        have the row).
    """
    governance_dir = Path(root) / ".governance"
    if not (governance_dir / "archive").is_dir():
        return False, "the project keeps no .governance/archive directory"
    if ARCHIVE_EVIDENCE_EFFECTIVE_DATE is None:
        return False, ("the archive stop's effective date is not set yet "
                       "(filled at candidate freeze)")
    unit_id = unit.get("flow_unit_id")
    started = _release_unit_started_on(root, unit_id)
    if started is None:
        return False, (f"the release unit {unit_id} has no readable start "
                       "time in the loop event log")
    if started < ARCHIVE_EVIDENCE_EFFECTIVE_DATE:
        return False, (f"the release unit {unit_id} started on "
                       f"{started.isoformat()}, before the archive stop's "
                       f"effective date {ARCHIVE_EVIDENCE_EFFECTIVE_DATE.isoformat()}")
    return True, ""


def _release_closure_ids(state, unit):
    """The release unit plus its transitive dependencies and children.

    Design 6.5 closure of the release unit: dependencies and child units are
    followed to a fixed point.  This is NARROWER than
    ``_dependency_waits(..., children=True)``: that traversal also follows
    acceptance successors (``acceptance_successors``) and the
    ``continues_scope`` / ``continues_contract`` branches.  The gap is the
    known issue recorded in addendum supplement 6 (the release closure does
    not include acceptance successors); the closure criterion itself is not
    changed here (review R14 N-4).
    """
    units = {item["flow_unit_id"]: item for item in state["flow_units"]}
    children = {}
    for item in units.values():
        children.setdefault(item.get("parent_unit_id"), []).append(
            item["flow_unit_id"])
    pending = list(unit["dependencies"])
    pending.extend(children.get(unit["flow_unit_id"], ()))
    closure = {unit["flow_unit_id"]}
    while pending:
        uid = pending.pop()
        if uid in closure or uid not in units:
            continue
        closure.add(uid)
        pending.extend(units[uid]["dependencies"])
        pending.extend(children.get(uid, ()))
    return closure


def _archive_evidence_ref(root, cell, archive_index):
    """Whether the row's typed refs resolve to the archive index (design 6.4)."""
    for match in _ARCHIVE_REF_ITEM.finditer(cell or ""):
        if match.group("kind").strip() != "repo_file":
            continue
        state = (match.group("state") or "").strip()
        if state and state != "resolvable":
            continue
        value = match.group("value").strip().replace("\\", "/")
        try:
            candidate = (Path(root) / value).resolve()
        except (OSError, ValueError):
            continue
        if candidate == archive_index and candidate.is_file():
            return True
    return False


def _archive_evidence_issue(root, unit, version):
    """Design 6.4 stop point: one qualifying G9 archive evidence row.

    DEC-629's "archive, verify its index, pass the strict check before
    merging" used to rest on the archive-integrity face; that face is
    report-only now, so the formal release gate reads the evidence row the
    archive step wrote.  The row reader is the existing family reader
    (``archive_indexing.iter_evidence_family_rows``: hot ledger, then the
    archive volumes), never a private file walk or text split (review R14
    N-5).  A row must be written by one of the two commands named in the
    remedy: a hand-written row carries no writer marker, declares no layout,
    and does not satisfy the stop (review R17 N-5).  Applicability (no
    archive directory / pre-freeze / no readable start / historical unit) is
    decided once by :func:`archive_stop_applicability` and disclosed by the
    callers, never silently skipped (review R14 must-fix 1).
    """
    applicable, _reason = archive_stop_applicability(root, unit)
    if not applicable:
        return None
    from archive_indexing import (evidence_archive_files,
                                  iter_evidence_family_rows)
    from checks.evidence_domain import parse_evidence_writer_marker
    from governance_readers import split_governance_table_row

    task_id = unit.get("task_id")
    remedy = (
        'archive verify --record-evidence --task {task} --gate G9（或 '
        'evidence-append --task {task} --type 治理数据归档 --gate G9 '
        '--conclusion <通过> --artifacts archive/index.md '
        '--refs "repo_file:.governance/archive/index.md"）；该行必须由这两个命令'
        '之一写入（带写入器标记），手写行不满足停点').format(task=task_id)
    governance_dir = Path(root) / ".governance"
    try:
        archives = list(evidence_archive_files(
            governance_dir / "archive" / "evidence"))
        rows = list(iter_evidence_family_rows(
            governance_dir / "evidence-log.md", archives, "| EVD-"))
    except (OSError, UnicodeError) as exc:
        return (f"archive evidence row could not be read ({exc}) — rerun "
                "after repairing the ledger")
    archive_index = (governance_dir / "archive" / "index.md").resolve()
    failures = []
    for row in rows:
        parts = [part.strip()
                 for part in split_governance_table_row(row["line"])]
        if len(parts) < 11 or parts[2] != task_id:
            continue
        if parse_evidence_writer_marker(parts[5]) is None:
            # A row without the writer marker declares no layout of its own;
            # the canonical writer always carries it (the previous header-
            # based reader skipped the same rows when no header declared the
            # type column).
            continue
        reasons = []
        if "归档" not in parts[3]:
            reasons.append(f"证据类型 {parts[3]!r} 不含「归档」")
        gate = parts[9]
        if gate.upper() != "G9":
            reasons.append(f"关联 Gate 是 {gate or '<空>'}，不是 G9")
        conclusion = parts[10]
        if (not conclusion
                or any(token in conclusion.casefold()
                       for token in _ARCHIVE_CONCLUSION_FAILURES)):
            reasons.append(f"结论 {conclusion or '<空>'} 是失败/空")
        if not _archive_evidence_ref(root, parts[6], archive_index):
            reasons.append("原件位置/证据位置没有可解析到 "
                           ".governance/archive/index.md 的 refs[]")
        if not reasons:
            return None
        failures.append("；".join(reasons))
    if failures:
        return (f"{version}: archive evidence row(s) for {task_id} do not "
                f"qualify — " + " / ".join(failures) + f"；补救：{remedy}")
    return (f"{version}: missing archive evidence row for task {task_id} — "
            "need 对应任务 ID、证据类型含「归档」、关联 Gate=G9、结论非失败、"
            f"refs 可解析到 .governance/archive/index.md；补救：{remedy}")


def release_archive_stop_disclosure(root, unit_id, version):
    """Read-only disclosure of release units whose archive stop is not applicable.

    Review R14 must-fix 1: the stop point must never be skipped invisibly.
    ``release_issues`` keeps its return shape; the release readiness face and
    governance check 37 call this to print one ``[INFO]`` line per unit.  The
    predicate is the same :func:`archive_stop_applicability` the stop uses.
    """
    from governance_readers import read_health_snapshot

    try:
        state = read_health_snapshot(_payload, runtime_path(root))
    except (OSError, ValueError):
        return []
    units = [unit for unit in state["flow_units"]
             if unit["gate_state"]["gate_id"] == "G9"
             and unit.get("release_version") == version and version
             and (not unit_id or unit["flow_unit_id"] == unit_id)]
    notes = []
    for unit in units:
        try:
            applicable, reason = archive_stop_applicability(root, unit)
        except (ValueError, OSError, TypeError, KeyError) as exc:
            # The same capture ``release_issues`` uses (review R17 N-1/N-2):
            # a mis-typed effective date or a corrupt start-time row degrades
            # to a disclosure, never aborts the release check or check 37.
            # Review R19 N-1: this is NOT "not applicable" — the gate fails
            # on the same condition, so it gets its own prefix.
            notes.append(
                f"archive stop applicability unreadable: "
                f"{unit['flow_unit_id']} ({version}) — the effective date or "
                f"start time could not be read ({exc})")
            continue
        if not applicable:
            notes.append(
                f"archive stop not applicable: {unit['flow_unit_id']} "
                f"({version}) — {reason}")
    return notes


def release_issues(root, unit_id, version):
    from checks.loop_receipts import PublishedReceiptScan
    from governance_readers import read_health_snapshot
    from loop_alignment import validate_release_recheck_review

    try:
        state = read_health_snapshot(_payload, runtime_path(root))
        units = [unit for unit in state["flow_units"] if unit["gate_state"]["gate_id"] == "G9"
                 and unit.get("release_version") == version and version
                 and (not unit_id or unit["flow_unit_id"] == unit_id)]
        if len(units) != 1:
            return ["release requires one G9 work unit bound to this version"]
        unit = units[0]
        if unit["runtime_status"] != "completed" or unit["gate_state"]["status"] != "passed" or not unit["gate_state"]["evidence_refs"]:
            return [f"{unit['flow_unit_id']}: release review for {version} is pending"]
        # FIX-709 (design 6.5): the published-receipt scan covers the release
        # unit's own closure only — another version's completed unit must not
        # put its review objects into this release's scan.
        closure = _release_closure_ids(state, unit)
        scan = PublishedReceiptScan(
            u["gate_history"][-1]["evidence_ref"] for u in state["flow_units"]
            if u["flow_unit_id"] in closure
            and u["runtime_status"] == "completed" and u.get("gate_history"))
        if waiting := _unfinished(root, state, unit, children=True, published_scan=scan):
            return [f"unresolved release work: {', '.join(waiting)}"]
        if issue := loop_revalidation.exit_issue(root, unit, loop_revalidation.owner_for(state, unit)):
            return [issue]
        ref = unit["gate_state"]["evidence_refs"][-1]
        rid = "REVIEW-" + ref.removeprefix("review-").removesuffix(".md")
        slug = re.search(r"(-R[0-9]+)-(.+)$", rid)
        if slug:
            rid = rid[:slug.start(2)] + slug.group(2).upper()
        _, binding, receipt = _review_receipt(root, unit, "G9", rid)
        if (binding.get("release_version") != version or receipt["reviewer"] != binding.get("release_reviewer")
                or binding.get("release_reviewer") != unit.get("release_reviewer")):
            return ["release needs its designated reviewer and exact candidate version"]
        if receipt["verdict"] not in ("APPROVED", "APPROVED_WITH_NOTES"):
            return ["release review did not approve this version"]
        validate_release_recheck_review(root, unit, "G9", binding, receipt, consumed_ref=ref)
        # FIX-709 (design 6.4): the archive stop point — DEC-629's archive +
        # index verification must be recorded before this release may pass.
        if issue := _archive_evidence_issue(root, unit, version):
            return [issue]
        return []
    except (ValueError, OSError, TypeError, KeyError) as exc:
        return [str(exc)]


def add_arguments(parser):
    from loop_alignment import TECHNICAL_LINKAGE_REMEDY

    actions = parser.add_subparsers(dest="action", required=True)
    new = actions.add_parser("start", help="Open one goal and its acceptance condition")
    new.add_argument("--unit", required=True, help="Stable ID of the work unit to open or replay")
    new.add_argument("--goal", help="Defaults to the previous unit goal with --after")
    new.add_argument("--intent", help="Exact original user request that this unit serves")
    new.add_argument("--authority", help="Project-designated person authorized to revise the root intent "
                                         "(授权人可未指定；未指定时不能改验收标准 — without one, only counterevidence "
                                         "under the original acceptance can be revised. "
                                         + TECHNICAL_LINKAGE_REMEDY + ")")
    new.add_argument("--adopt-legacy", help="Reference an older unit while opening a separate newly confirmed root")
    new.add_argument("--intent-source", help="Project-relative original response confirming the newly adopted intent")
    new.add_argument("--acceptance", help="Defaults to registered task acceptance")
    new.add_argument("--product-goal", help="Verify this ordinary delivery or release against the named project product contract")
    new.add_argument("--criteria", type=json.loads, help="Frozen product criteria as a JSON map, matching the named product contract")
    new.add_argument("--criterion", dest="scope", action="append", default=[], help="Root criterion served by a child")
    new.add_argument("--candidate", dest="scope_artifact", help="Specific component checked by a scoped child")
    new.add_argument("--tier", required=True, choices=TIERS, help="Loop tier driving this unit")
    new.add_argument("--gate", help="Defaults to the entry condition of the selected loop tier")
    new.add_argument("--after", help="Continue from a completed unit and its acceptance")
    new.add_argument("--from-learning", help="Use this opportunity from --after as the new goal and acceptance")
    new.add_argument("--check-command", type=json.loads, help="JSON argument array for a scoped inner-loop acceptance")
    new.add_argument("--expect-output", help="Exact UTF-8 stdout (LF/CRLF equivalent; one final newline optional)")
    new.add_argument("--parent", help="Existing parent work unit ID")
    new.add_argument("--task", help="Task ID that owns this unit (defaults to --unit)")
    new.add_argument("--depends-on", action="append", default=[], help="Exact prerequisite unit ID, or a task ID for all of its current units. Exact unit wins; list individual units to select others. Repeat per reference.")
    new.add_argument("--release-reviewer", help="Identified release signatory (defaults to Release Reviewer)")
    new.add_argument("--release-version", help="Version certified by a release work unit")
    learn = actions.add_parser("learn", help="Record an observed decision or a proposed follow-up")
    learn.add_argument("--unit", required=True, help="Work unit receiving this learning")
    learn.add_argument("--id", dest="learning_id", required=True, help="ID of this learning entry within the unit")
    learn.add_argument("--kind", choices=("decision", "opportunity", "note"), required=True, help="Type of learning entry")
    learn.add_argument("--observation", required=True, help="What the evidence showed")
    learn.add_argument("--action", dest="action_text", required=True, help="The chosen approach or proposed next goal")
    learn.add_argument("--validation", required=True, help="How to check the result")
    learn.add_argument("--evidence", required=True, help="Project-relative file supporting this observation")
    learn.add_argument("--criterion", action="append", default=[], help="Criterion to recheck against the chosen candidate")
    learn.add_argument("--candidate", help="Project-relative artifact evaluated by the next acceptance receipt")
    learn.add_argument("--supersedes", help="ID of the previous selected candidate for the same criteria")
    revision = actions.add_parser(
        "revise",
        help="Import scoped counterevidence or a recorded authorization",
        description="Import scoped counterevidence or a recorded authorization. "
                    "授权人可未指定；未指定时不能改验收标准 — a unit admitted without a designated "
                    "authority can only import counterevidence under its original acceptance. "
                    + TECHNICAL_LINKAGE_REMEDY)
    revision.add_argument("--unit", required=True, help="Work unit whose contract is being revised")
    revision.add_argument("--evidence", required=True)
    revision.add_argument("--decision", help="Registered decision approving the exact revision evidence digest")
    recheck = actions.add_parser("recheck", help="Reopen a previously certified unit whose current acceptance is stale")
    recheck.add_argument("--unit", required=True, help="Previously certified work unit to recheck")
    bind = actions.add_parser("bind-product", help="Bind a product whose root criteria were registered before the artifact existed")
    bind.add_argument("--unit", required=True, help="Work unit whose product artifact is now available")
    reopen = actions.add_parser("resume", help="Resume rework after a documented blocker resolution")
    reopen.add_argument("--unit", required=True, help="Blocked work unit to resume")
    reopen.add_argument("--evidence", required=True, help="Project-relative resolution evidence file")
    reopen.add_argument("--actor", required=True, help="Person or executor recording the resolution")
    verify = actions.add_parser(
        "verify",
        help=(f"Run the predeclared acceptance check from the project root; "
              f"over {_VERIFY_LONG_RUNNING_DISCLOSURE_SECONDS}s only discloses, "
              f"fallback timeout {_VERIFY_DEFAULT_TIMEOUT_SECONDS}s"))
    verify.add_argument("--unit", required=True, help="Work unit whose declared command is to be verified")
    verify.add_argument(
        "--timeout", type=int, default=None, metavar="SECONDS",
        help=(f"Explicit timeout in seconds (no upper bound); the "
              f"{_VERIFY_DEFAULT_TIMEOUT_SECONDS}-second fallback applies only when omitted"))
    accept = actions.add_parser("accept", help="Apply the independent product receipt to an ordinary delivery")
    accept.add_argument("--unit", required=True, help="Delivery work unit whose receipt is to be applied")
    read = actions.add_parser("status", help="Resume from current results and evidence")
    read.add_argument("--release-scope", default=None, metavar="X.Y.Z",
                      help="Internal (FIX-709): limit units to this release's "
                           "work-unit closure and disclose 'scoped to release <version>'")
    budget = actions.add_parser("budget", help="Read or change this project's WIP budgets and history")
    budget.add_argument("--set", dest="budget_settings", action="append", default=[],
                        metavar="TIER=COUNT", help="Set a non-negative budget for one tier; repeat per tier")
    budget.add_argument("--reset", dest="budget_resets", action="append", default=[],
                        metavar="TIER", help="Restore one tier to its default; repeat per tier")
    budget.add_argument("--actor", help="Identified operator making a change")
    budget.add_argument("--reason", help="Reason for the change; required with --set or --reset")
    materials = actions.add_parser("materials", help="Find material for this unit without opening original content")
    materials.add_argument("--unit", required=True)
    choice = materials.add_mutually_exclusive_group()
    choice.add_argument("--query", help="Match terms in scoped record metadata")
    choice.add_argument("--ref", help="Locate one exact reference returned by this command")
    choice.add_argument("--check", action="store_true", help="Check registered material and its original references for this unit")
    materials.add_argument("--json", action="store_true", help="JSON output (default)")
    materials.add_argument("--offset", type=int, help="Start at this zero-based location in the selected --ref")
    read.add_argument("--unit", help="Show only the named work unit")
    read.add_argument("--json", action="store_true", help="Print the status as JSON (default)")
    read.add_argument(
        "--brief", action="store_true",
        help="Optional compact status (text, or compact JSON with --json/"
             "--format json; ≤2,500 bytes); default output unchanged")
    phase = actions.add_parser("step", help="Record an executor observation")
    phase.add_argument("--unit", required=True, help="Work unit taking this step")
    phase.add_argument("--phase", required=True, choices=("act", "observe", "reflect"), help="Next execution phase for this work unit")
    check = actions.add_parser(
        "gate", help="Apply an existing review receipt to its work unit",
        description="Apply an existing review receipt once. An exact retry returns its recorded decision. "
                    "The receipt binds the unit's gate and iteration at registration; after the unit advances, "
                    "use a receipt for the new attempt. review-record --round counts rework reviews, starting "
                    "at R0 for the initial review.")
    check.add_argument("--unit", required=True, help="Work unit named by the receipt")
    check.add_argument("--gate", required=True, help="Gate bound when the review was registered (for example G6)")
    check.add_argument("--review", required=True, help="Recorded review receipt ID (for example REVIEW-FIX-123-R0)")


def run(root, args):
    try:
        return _run(root, args)
    except _LoopDiagnostic as exc:
        from cli_diagnostics import Refusal
        raise Refusal(exc.code, str(exc), remedy=exc.remedy,
                      details={**exc.details, "cause_key": exc.cause_key}) from exc


def _run(root, args):
    if args.action == "budget":
        from loop_wip_budget import configure
        return configure(root, settings=args.budget_settings, resets=args.budget_resets,
                         actor=args.actor, reason=args.reason)
    if args.action == "materials":
        from loop_materials import lookup
        return lookup(root, args.unit, query=args.query, ref=args.ref, check=args.check, offset=args.offset)
    if args.action == "start":
        return start(root, unit_id=args.unit, goal=args.goal, tier=args.tier, gate=args.gate,
                     acceptance=args.acceptance, parent=args.parent, task=args.task,
                     dependencies=args.depends_on, release_version=args.release_version, after=args.after,
                     intent=args.intent, from_learning=args.from_learning,
                     criteria=args.criteria, scope=args.scope, product_goal=args.product_goal, authority=args.authority,
                     scope_artifact=args.scope_artifact, adopt_legacy=args.adopt_legacy, intent_source=args.intent_source,
                     check_command=args.check_command, expect_output=args.expect_output, release_reviewer=args.release_reviewer,
                     explain_replay=True)
    if args.action == "learn":
        from loop_learning import record
        return record(root, args.unit, args.learning_id, args.kind, args.observation,
                      args.action_text, args.validation, args.evidence,
                      criteria=args.criterion, candidate=args.candidate, supersedes=args.supersedes)
    if args.action == "revise":
        from loop_alignment import revise
        return revise(root, args.unit, args.evidence, args.decision)
    if args.action == "recheck":
        from loop_alignment import recheck
        return recheck(root, args.unit)
    if args.action == "bind-product":
        from loop_alignment import bind_product
        return bind_product(root, args.unit)
    if args.action == "resume":
        from governance_readers import registered_lock_tasks, task_lock_remedy
        unit = resume(root, args.unit, args.evidence, args.actor)
        remedy = task_lock_remedy(unit.get("task_id"), registered_lock_tasks(root))
        return dict(unit, note="task_locks_not_held", remedy=remedy) if remedy else unit
    if args.action == "verify":
        return verify_command(root, args.unit, timeout_seconds=args.timeout)
    if args.action == "accept":
        return accept_delivery(root, args.unit, ordinary_only=True)
    if args.action == "step":
        return step(root, args.unit, args.phase)
    if args.action == "gate":
        return gate_review(root, args.unit, args.gate, args.review)
    from governance_readers import loop_state
    from task_row_mutations import status_task_row_hints
    if getattr(args, "brief", False):
        # FEAT-146 D3 (design §3): optional compact status.  Governance
        # directory missing short-circuits BEFORE loop_state (exit 0), ahead
        # of unknown-unit/empty; the default path below is untouched.
        import loop_status_brief
        json_mode = loop_status_brief.json_requested(args)
        gov_dir = Path(root) / ".governance"
        if not gov_dir.is_dir():
            return loop_status_brief.build_governance_missing_brief(
                root, json_mode=json_mode)
        report = loop_state(root, include_wip=True)
        release_version = getattr(args, "release_scope", None)
        if release_version:
            import release_scope
            report = release_scope.scope_units_view(
                report, release_version, governance_dir=gov_dir)
        selected = None
        if args.unit and report.get("state") != "invalid":
            selected = loop_status_brief.match_unit(
                report.get("units") or [], args.unit)
            if selected is None:
                if report.get("message"):
                    raise ValueError(report["message"])
                raise _unknown_unit(args.unit)
        return loop_status_brief.build_status_brief(
            root, report, selected=selected, json_mode=json_mode)
    report = loop_state(root, include_wip=True)
    # FIX-709 (design 6.6): the internal --release-scope option limits the
    # status view to this release's work-unit closure and discloses it.
    release_version = getattr(args, "release_scope", None)
    if release_version:
        import release_scope
        report = release_scope.scope_units_view(
            report, release_version,
            governance_dir=Path(root) / ".governance")
    if args.unit:
        for unit in report["units"]:
            if unit["flow_unit_id"] == args.unit:
                result = status_task_row_hints(root, unit, report["units"])
                if release_version:
                    result = {**result,
                              "scope_message": report["scope_message"]}
                return result
        if report.get("message"):
            raise ValueError(report["message"])
        raise _unknown_unit(args.unit)
    return status_task_row_hints(root, report, report["units"])


def _continue_recheck(path, unit, phase, reopening):
    """Pin the second CAS to the activation and report both commits on a partial failure."""
    from cli_diagnostics import Refusal

    unit_id = unit["flow_unit_id"]
    try:
        transition = loop_paro_engine.apply_transition(unit_id, phase, runtime_file=path, event_log=True,
                                                       actor="executor", side_effects=_open_work_guard(unit, action="reopened"))
    except (OSError, ValueError, RecursionError) as exc:
        detail = {"unit": unit_id, "state_committed": None, "new_cas_version": None,
                  "recovery": "Re-read the unit CAS and its phase events before continuing."}
        if reopening:
            detail["reopening"] = reopening
        raise Refusal("command_refused", str(exc), details=detail) from exc
    if transition.success and not transition.diagnostics:
        return transition.unit
    detail = dict(transition.diagnostics or {"unit": unit_id, "state_committed": False,
                                             "from_cas_version": transition.from_cas_version,
                                             "new_cas_version": None, "events": []})
    if reopening:
        detail["reopening"] = reopening
    message = "historical step committed with a runtime or event write error" if transition.success else transition.reason
    raise Refusal("command_refused", message, details=detail)


def _open_work_guard(unit, *, action="expected"):
    unit_id = unit["flow_unit_id"]
    version = unit["loop_state"]["cas_version"]

    def require_version(candidate, event):
        # The engine has applied the new phase but has not bumped the source CAS yet.
        # It compares that source again under the commit lock before any runtime write.
        _assert_open(candidate)
        observed = candidate["loop_state"]["cas_version"]
        if observed != version:
            raise ValueError(f"CAS conflict: {action} {unit_id} at {version}, observed {observed}")
        return candidate

    return require_version


def _step_recovery(detail):
    committed = detail["state_committed"]
    if committed is True:
        return detail["recovery"]
    if committed is False:
        if any(event["event_type"] == "wip_deny" for event in detail["events"]):
            return ("Wait for a slot to be released, then make a new step attempt. Check the original "
                    "event ID in the log and preserve any gap in the denial history.")
        return "Resolve the reported write error, then retry the original step."
    return ("Read the unit phase in .governance/flow-unit-runtime.json and compare its current CAS with the "
            "original and candidate CAS before deciding whether to retry. Preserve both runtime and log if still unknown.")


def _start_dormant_step(path, state, unit, phase):
    """Admit a previously unstarted unit and perform its first step in one CAS."""
    root = path.parent.parent
    _require_dependencies(root, state, unit)
    if unit["gate_state"]["status"] == "passed":
        raise ValueError(f"{unit['flow_unit_id']} is dormant, gate passed")
    if phase not in ("act", "observe", "reflect"):
        raise ValueError("step requires act, observe or reflect")
    legal, reason = loop_paro_engine.validate_transition(loop_paro_engine.PLAN, phase)
    if not legal:
        raise ValueError(reason)

    def check(current, actual):
        if loop_paro_engine._json_value_text(actual) != loop_paro_engine._json_value_text(unit):
            raise ValueError("work unit changed before its first step; repeat the check")
        _require_dependencies(root, current, actual)
        return {}

    return loop_paro_engine.apply_transition(unit["flow_unit_id"], phase, runtime_file=path,
                                             event_log=True, actor="executor", first_work_check=check)


def step(root, unit_id, phase):
    path = runtime_path(root)
    with loop_event_log._cross_process_lock(path):
        state = _payload(path)
        initial = _unit(state, unit_id)
        reopening = {} if _pending_recheck(initial) else None
        if (initial["runtime_status"] == "dormant" and reopening is None
                and "cas_version" not in initial["loop_state"]):
            transition = _start_dormant_step(path, state, initial, phase)
        else:
            unit = _admit(path, initial, reopening=reopening)
            _assert_open(unit)
            # Historical activation checked the actual dependencies under its CAS lock.
            if reopening is None:
                _require_dependencies(root, state, unit)
            if unit["loop_state"]["agent_phase"] == phase:
                return unit
            if phase not in ("act", "observe", "reflect"):
                if reopening:
                    from cli_diagnostics import Refusal
                    raise Refusal("command_refused", "step requires act, observe or reflect", details={"reopening": reopening})
                raise ValueError("step requires act, observe or reflect")
            if reopening is not None:
                return _continue_recheck(path, unit, phase, reopening)
            transition = loop_paro_engine.apply_transition(unit_id, phase, runtime_file=path,
                                                           event_log=True, actor="executor")
        if transition.diagnostics:
            from cli_diagnostics import Refusal
            message = "step committed with a runtime or event write error" if transition.success else transition.reason
            raise Refusal("command_refused", message, remedy=_step_recovery(transition.diagnostics),
                          details=transition.diagnostics)
        if not transition.success:
            raise ValueError(transition.reason)
        return transition.unit


def _binding_candidate(unit):
    return {"unit": unit["flow_unit_id"], "status": unit["runtime_status"],
            "gate": unit["gate_state"]["gate_id"]}


def _signable_roles(gate):
    """Registry reviewer roles whose entries cover ``gate`` (REL-108 S6)."""
    registry, issues = loop_engine.load_loop_registry()
    if issues or not isinstance(registry, dict):
        return []
    return sorted(role for role, gates in (registry.get("reviewer_gates") or {}).items()
                  if gate in (gates or ()))


def _unit_listing(units):
    return ", ".join("{0} ({1})".format(u["flow_unit_id"], u["runtime_status"])
                     for u in units)


def _open_binding_candidates(units, task, unit_id, gate, allowed_gates):
    """The one binding filter (REL-108 S6): open units matching the whole scope."""
    return [u for u in units if u["task_id"] == task
            and (not unit_id or u["flow_unit_id"] == unit_id)
            and (not gate or u["gate_state"]["gate_id"] == gate)
            and (allowed_gates is None or u["gate_state"]["gate_id"] in allowed_gates)
            and u["runtime_status"] in _OPEN_UNIT_STATUSES]


def _binding_refusal(state, task, unit_id, gate, allowed_gates, candidates):
    """Locate the object that failed the review binding, for the caller to act on.

    REL-108 S6: the units the old filter dropped silently are classified and
    named. ``details.cause_key`` subdivides the cause (it is never an error
    code); ``details.candidates`` carries the units considered as
    ``unit``/``status``/``gate``. Priority: reviewer scope, task-is-a-unit,
    no open unit, no unit, ambiguous, scope mismatch (the sixth design row).
    """
    from cli_diagnostics import Refusal
    units = state["flow_units"]
    task_units = [u for u in units if u["task_id"] == task]
    open_units = [u for u in task_units if u["runtime_status"] in _OPEN_UNIT_STATUSES]
    open_scoped = [u for u in open_units
                   if (not unit_id or u["flow_unit_id"] == unit_id)
                   and (not gate or u["gate_state"]["gate_id"] == gate)]
    message = f"{task}: expected one matching open work unit, found {len(candidates)}"

    def refusal(cause_key, cause, remedy, considered, **extra_details):
        details = {"cause_key": cause_key, "task": task,
                   "candidates": [_binding_candidate(u) for u in considered]}
        details.update(extra_details)
        return Refusal("loop_binding", message, cause=cause, remedy=remedy,
                       details=details)

    if allowed_gates is not None and open_scoped and not candidates:
        gates = sorted({u["gate_state"]["gate_id"] for u in open_scoped})
        roles = sorted({role for g in gates for role in _signable_roles(g)})
        cause = "gate {0} for {1} is outside this reviewer's signable gates ({2})".format(
            ", ".join(gates), _unit_listing(open_scoped),
            ", ".join(sorted(allowed_gates)) or "none")
        if roles:
            remedy = ("gate {0} must be signed by a registry role that may sign it "
                      "<one of: {1}>; re-run with --reviewer set to the role that "
                      "actually signs; or {2}".format(
                          ", ".join(gates),
                          ", ".join('"{0}"'.format(role) for role in roles),
                          _RECORD_ONLY_CONSEQUENCE))
        else:
            remedy = "No registered reviewer role can sign {0}; {1}".format(
                ", ".join(gates), _RECORD_ONLY_CONSEQUENCE)
        return refusal("reviewer_gate_not_allowed", cause, remedy, open_scoped,
                       signable_roles=roles)
    if not task_units:
        named = next((u for u in units if u["flow_unit_id"] == task), None)
        if named is not None:
            cause = "{0} is a work unit id, not a task id; its task is {1}".format(
                task, named["task_id"])
            remedy = ("Pass the task id with --task {0}, or add --unit {1} to a "
                      "request that names that task".format(named["task_id"], task))
            return refusal("unit_not_found", cause, remedy, [named])
        cause = "task {0} has no work unit in the loop runtime".format(task)
        remedy = ("Declare one with: loop start --unit <id> --task {0} --tier inner "
                  "--goal <goal> --acceptance <criterion>; or {1}".format(
                      task, _RECORD_ONLY_CONSEQUENCE))
        return refusal("unit_not_found", cause, remedy, [])
    if not any(u["runtime_status"] in _OPEN_UNIT_STATUSES for u in task_units):
        blocked = [u for u in task_units if u["runtime_status"] == "blocked"]
        completed = [u for u in task_units if u["runtime_status"] == "completed"]
        steps = []
        if completed:
            steps.append("for a completed unit: {0}".format(_RECORD_ONLY_CONSEQUENCE))
        if blocked:
            steps.append("a blocked unit is resolved first, one unit per run: "
                         "loop resume --unit <one of: {0}> --evidence "
                         "<project-relative resolution evidence file> --actor "
                         "<actor>".format(
                             ", ".join(u["flow_unit_id"] for u in blocked)))
        if not steps:
            steps.append("declare a new unit with: loop start --unit <id> --task {0} "
                         "--tier inner --goal <goal> --acceptance <criterion>".format(task))
        cause = "task {0} has no open work unit: {1}".format(
            task, _unit_listing(task_units))
        return refusal("unit_not_found", cause, "; or ".join(steps), task_units)
    if len(candidates) > 1:
        cause = "task {0} has {1} open units for this scope: {2}".format(
            task, len(candidates), _unit_listing(candidates))
        remedy = "Re-run with --unit <one of: {0}>".format(
            ", ".join(u["flow_unit_id"] for u in candidates))
        return refusal("unit_ambiguous", cause, remedy, candidates)
    named_unit = next((u for u in open_units if u["flow_unit_id"] == unit_id), None)
    gate_units = [u for u in open_units
                  if gate and u["gate_state"]["gate_id"] == gate]
    excluded, remedies = [], []
    if unit_id and named_unit is None:
        excluded.append("unit {0} is not an open unit of task {1}".format(
            unit_id, task))
        unit_choices = gate_units or open_units
        remedies.append("Re-run with --unit <one of: {0}> or drop --unit".format(
            ", ".join(u["flow_unit_id"] for u in unit_choices)))
    if gate and not gate_units:
        excluded.append("no open unit of task {0} sits at gate {1}".format(
            task, gate))
        gate_choices = ([named_unit["gate_state"]["gate_id"]] if named_unit is not None
                        else sorted({u["gate_state"]["gate_id"] for u in open_units}))
        remedies.append("Re-run with --gate <one of: {0}> or drop --gate".format(
            ", ".join(gate_choices)))
    if (named_unit is not None and gate_units
            and named_unit["gate_state"]["gate_id"] != gate):
        excluded.append(
            "unit {0} is open at gate {1}, not gate {2}; open at gate {2}: "
            "{3}".format(unit_id, named_unit["gate_state"]["gate_id"], gate,
                         ", ".join(u["flow_unit_id"] for u in gate_units)))
        remedies.append("Re-run with --unit <one of: {0}> or drop --gate".format(
            ", ".join(u["flow_unit_id"] for u in gate_units)))
    cause = ("task {0} has open units, but the requested scope excludes every "
             "one: {1}; open: {2}".format(
                 task, "; ".join(excluded), _unit_listing(open_units)))
    remedy = "{0}; or {1}".format("; ".join(remedies), _RECORD_ONLY_CONSEQUENCE)
    return refusal("unit_scope_mismatch", cause, remedy, open_units)


def review_binding(root, task, unit_id=None, gate=None, *, allowed_gates=None, prepare_only=False):
    """Select a real unit and capture its iteration before recording a review."""
    state = _payload(runtime_path(root))
    candidates = _open_binding_candidates(
        state["flow_units"], task, unit_id, gate, allowed_gates)
    if len(candidates) != 1:
        raise _binding_refusal(state, task, unit_id, gate, allowed_gates, candidates)
    path = runtime_path(root)
    unit = _unit(state, candidates[0]["flow_unit_id"])
    if not prepare_only:
        with loop_event_log._cross_process_lock(path):
            unit = _admit(path, _unit(_payload(path), unit["flow_unit_id"]))
    if not prepare_only or unit["runtime_status"] != "dormant":
        _assert_open(unit)
    binding = {"unit": unit["flow_unit_id"], "gate": unit["gate_state"]["gate_id"],
            "iteration": unit["loop_state"]["loop_count"], "attempt": len(unit.get("gate_history", []))}
    if binding["gate"] == "G9" and unit.get("release_version"):
        binding.update(release_version=unit["release_version"], release_reviewer=unit["release_reviewer"])
    if binding["gate"] in ("G6", "G7", "G9", "G11") and (not unit.get("product_goal") or binding["gate"] == "G9"):
        product = (loop_revalidation.product_result(root, unit)
                   if unit.get("product_goal") and binding["gate"] == "G9" else None)
        proof = loop_revalidation.snapshot(root, unit, loop_revalidation.owner_for(state, unit), product=product)
        if proof:
            binding["outcome_check"] = proof
    return binding


def _review_receipt(root, unit, gate, review_id, *, published=False, ledger=None, review_objects=None,
                    published_scan=None, expected_delta_base=None, purpose="authorize", disclosures=None):
    """Match the machine record to its committed review transaction and pinned report."""
    from checks.loop_receipts import checked_review_ledger, formal_review, health_receipt_scan
    from review_record import (closed_history_pruned, path_window_only_trust_conflict,
                               verify_review_trust, _path_window_field_lines)
    if not REVIEW_ID.fullmatch(review_id):
        raise ValueError("expected a recorded review id")
    effective_purpose = "history" if purpose == "history" else "authorize"
    trust_scan = health_receipt_scan(root, published_scan if published else None)
    writer = ledger if ledger is not None else checked_review_ledger(root)
    name, text, receipt = formal_review(root, unit, gate, review_id, ledger=writer, scan=published_scan)
    review = runtime_path(root).parent / name
    task, rnd = receipt["task_id"], receipt["round"]
    field_lines = re.findall(r"^- ([a-z_0-9]+): (.+)$", text, re.MULTILINE)
    fields = dict(field_lines)
    for key in ("unit", "gate", "task", "round", "report", "report_sha256", "snapshot_commit", "snapshot_worktree",
                "snapshot_tree", "reviewer", "iteration", "attempt", "date", "scope", "outcome_check",
                "release_reviewer", "release_version", "path_window"):
        if key == "path_window":
            count = len(_path_window_field_lines(text))
        else:
            count = sum(name == key for name, value in field_lines)
        if count > 1:
            raise ValueError(f"duplicate review receipt field {key}")
    verdicts = re.findall(r"^\*\*审查结论\*\*: \*\*([A-Z_]+)\*\*$", text, re.MULTILINE)
    if len(verdicts) != 1:
        raise ValueError("expected one machine-recorded ledger review and verdict")
    binding = receipt.get("loop_binding", {})
    expected = {"unit": unit["flow_unit_id"], "gate": gate, "task": task, "round": f"R{rnd}",
                "report": receipt["report_path"], "report_sha256": receipt["report_sha256"],
                "snapshot_commit": receipt["commit"], "snapshot_worktree": receipt["worktree"],
                "reviewer": receipt["reviewer"], "iteration": str(binding.get("iteration")),
                "attempt": str(binding.get("attempt")), "scope": receipt["scope"]}
    if (any(fields.get(k) != v for k, v in expected.items()) or
            binding.get("unit") != unit["flow_unit_id"] or binding.get("gate") != gate or
            receipt["verdict"] != verdicts[0] or receipt["task_id"] != task):
        raise _LoopDiagnostic(
            "loop_binding", "review_receipt_mismatch",
            "review scope, evidence or verdict disagrees with its ledger transaction",
            f"Run loop status --unit {unit['flow_unit_id']} --json and check the recorded review's unit, "
            "gate, report and verdict. Use the receipt registered for that unit and gate.")
    if expected_delta_base is not None:
        from review_record import _require_original_delta_base
        _require_original_delta_base(root, [value for key, value in field_lines if key == "delta_base"],
                                     expected_delta_base)
    if receipt["verdict"] == "APPROVED_WITH_NOTES":
        from checks.review_domain import _blocker_evidence_provably_zero, _parse_unresolved_blockers_fields
        facts = _parse_unresolved_blockers_fields(text.splitlines())
        if not ((facts["status"] == "valid" and facts["value"] == 0) or _blocker_evidence_provably_zero(facts)):
            raise ValueError("review receipt lacks its unambiguous zero-blocker declaration")
    if "outcome_check" in binding or "outcome_check" in fields:
        from ast import literal_eval
        try:
            recorded_outcome = literal_eval(fields.get("outcome_check", ""))
        except (ValueError, SyntaxError, RecursionError) as exc:
            raise ValueError("invalid review outcome binding") from exc
        if loop_paro_engine._json_value_text(recorded_outcome) != loop_paro_engine._json_value_text(binding.get("outcome_check")):
            raise ValueError("review outcome binding disagrees with its original transaction")
    if binding.get("release_reviewer") and binding["release_reviewer"] != receipt["reviewer"]:
        raise ValueError("review identity differs from the designated release reviewer")
    if any(fields.get(key) != binding.get(key) for key in ("release_reviewer", "release_version")):
        raise ValueError("release binding disagrees with the original receipt")
    if fields.get("snapshot_tree") != receipt.get("tree"):
        raise ValueError("review tree differs from its ledger transaction")
    for field, value in (("snapshot_bind", "hash"), ("snapshot_mode", "mode")):
        expected_pins = sorted((b["path"], b[value]) for b in receipt.get("bindings", []) if b.get(value))
        actual_pins = sorted(re.findall(r"^- " + field + r": (.+)=([^=\s]+)$", text, re.MULTILINE))
        if actual_pins != expected_pins:
            raise ValueError("review snapshot file bindings disagree with ledger")
    if trust_scan is not None:
        review_objects = trust_scan.objects_for(root, writer)
    if review_objects is not None:
        trust = review_objects.verify_record(review, root, current_worktree=not published,
                                              record_text=text, ledger=writer)
    else:
        trust = verify_review_trust(review, repo_root=root, current_worktree=not published,
                                    record_text=text, ledger=writer)
    if trust["verdict"] != "CLEAN":
        if (trust["verdict"] == "PRUNED" and effective_purpose == "history"
                and closed_history_pruned(trust, unit)):
            item = {"unit": unit["flow_unit_id"], "review": review_id,
                    "tree": fields.get("snapshot_tree") or receipt.get("tree")}
            if disclosures is not None:
                disclosures.append(item)
            else:
                from checks.loop_receipts import merge_receipt_disclosures
                merge_receipt_disclosures([item])
        elif path_window_only_trust_conflict(trust):
            # DEC-656: the display-only path_window line is not an
            # authorization input.  The trust face discloses an anchor
            # mismatch on its own; gate consumption keeps the pinned
            # report/tree/commit/binding decision.
            pass
        else:
            raise ValueError(f"review evidence {trust['verdict']}: {trust['reason']}")
    return name, binding, receipt


def _validate_review_inputs(root, state, unit, gate, binding, verdict, bindings, *, review_snapshot=None):
    """The same eligibility and candidate proof is required before registration and consumption."""
    if (unit.get("delivery_goal") and gate == "G9") or unit.get("acceptance_command"):
        raise ValueError("this unit requires its declared acceptance evidence")
    result = verdict
    if result in ("APPROVED", "APPROVED_WITH_NOTES"):
        from loop_alignment import validate_release_recheck_review

        validate_release_recheck_review(root, unit, gate, binding, review_snapshot)
        if waiting := _unfinished(root, state, unit, children=loop_engine.gate_requires_children(gate)):
            raise ValueError(f"unresolved child work or dependency: {', '.join(waiting)}")
        if gate in ("G6", "G7", "G9", "G11") and (not unit.get("product_goal") or gate == "G9"):
            product = loop_revalidation.product_result(root, unit) if gate == "G9" and unit.get("product_goal") else None
            if product and not product["pass"]:
                raise ValueError("product acceptance requires repair: " + ", ".join(product["issues"]))
            proof = loop_revalidation.snapshot(root, unit, loop_revalidation.owner_for(state, unit), product=product)
            if proof != binding.get("outcome_check"):
                raise ValueError("the reviewed scope, candidate or current receipt changed; obtain a new review")
            if proof and not product:
                pins = {pin["path"] for pin in bindings if pin.get("hash") != "unavailable"}
                required_pins = set(proof["candidates"])
                if pin := proof.get("scoped_artifact"):
                    required_pins.add(pin["path"])
                if not required_pins <= pins:
                    raise ValueError("bind the reviewed candidate using review-record --bind-file")
    elif result not in ("NEEDS_CHANGE", "BLOCKED"):
        raise ValueError(f"{result} does not certify a gate decision")


def start_review_work(root, task, binding, verdict, pins, confirm_review, *, review_snapshot=None,
                      registration_only=False):
    """Validate review work; deferred release registration runs under the caller's CAS lock."""
    path = runtime_path(root)
    state = _payload(path)
    unit = _unit(state, binding["unit"])
    def validate(current, actual):
        if (actual["task_id"] != task or actual["gate_state"]["gate_id"] != binding["gate"]
                or actual["loop_state"]["loop_count"] != binding["iteration"]
                or len(actual.get("gate_history", [])) != binding["attempt"]):
            raise ValueError("the review no longer matches the selected gate or attempt")
        _require_dependencies(root, current, actual)
        confirm_review()
        _validate_review_inputs(root, current, actual, binding["gate"], binding, verdict, pins,
                                review_snapshot=review_snapshot)
        return binding
    if registration_only:
        if not _pending_release_review(unit):
            raise ValueError("the release recheck changed before review registration; retry")
        validate(state, unit)
        budget = _reopening_budget(path, state, unit, actor="contract-recheck")
        if budget.event is None or not budget.admitted:
            raise ValueError(budget.reason)
        return unit
    actual, _, _ = _start_acceptance(path, state, unit, "review_record", validate)
    return actual


def gate_review(root, unit_id, gate, review_id):
    """Consume a verified review in the same runtime transaction as any other gate."""
    with loop_event_log._cross_process_lock(runtime_path(root)):
        return _gate_review_locked(root, unit_id, gate, review_id)


def _gate_review_locked(root, unit_id, gate, review_id):
    path = runtime_path(root)
    state = _payload(path)
    unit = _unit(state, unit_id)
    name, binding, receipt = _review_receipt(root, unit, gate, review_id)
    history = unit.get("gate_history", [])
    for index, entry in enumerate(history):
        if entry["evidence_ref"] == name:
            if (entry["gate"] != gate or entry["iteration"] != binding.get("iteration")
                    or index != binding.get("attempt") or entry["result"] != receipt["verdict"]
                    or entry["actor"] != receipt["reviewer"]):
                raise ValueError("review conflicts with the consumed gate attempt")
            return {"wired": True, "replayed": True, "review": review_id, "unit": unit_id,
                    "gate": gate, "decision": entry["decision"], "reason": entry.get("reason"),
                    "gate_status": unit["gate_state"]["status"]}
    if (gate != unit["gate_state"]["gate_id"] or binding.get("attempt") != len(history) or
            binding.get("iteration") != unit["loop_state"]["loop_count"]):
        from cli_diagnostics import Refusal
        attempt = binding["attempt"]
        competing = history[attempt].get("evidence_ref") if type(attempt) is int and 0 <= attempt < len(history) else None
        raise Refusal("loop_gate_pending", "review belongs to another gate or iteration",
                      remedy=f"Run loop status --unit {unit_id} --json to check the current gate and iteration. "
                             "Use a review registered for the current attempt; run review-record after the new review.",
                      details={"cause_key": "gate_iteration_mismatch", "review_id": review_id, "unit": unit_id, "gate": gate, "attempt": attempt,
                               "current_attempt": len(history), "cas_version": unit["loop_state"]["cas_version"],
                               "consumed_by": competing})
    def validate(current, actual):
        _validate_review_inputs(root, current, actual, gate, binding, receipt["verdict"],
                                receipt.get("bindings", []), review_snapshot=receipt)

    pending_release = _pending_release_review(unit)
    if pending_release:
        # Registration is already durable; only a live, consumable receipt can activate this unit.
        reopening = {}

        def confirm(current, actual):
            if (loop_paro_engine._json_value_text(actual) != loop_paro_engine._json_value_text(unit)
                    or _review_receipt(root, actual, gate, review_id) != (name, binding, receipt)):
                raise ValueError("the release recheck or its original registration changed before consumption")
            validate(current, actual)
            return reopening

        unit = _admit(path, unit, reopening=confirm)
        if not reopening:
            raise ValueError("another writer reopened the historical attempt; repeat the check")
    else:
        _assert_open(unit, root)
        validate(state, unit)
    guard = _release_candidate_guard(root, unit_id, gate, binding, receipt, name, unit)
    from cli_diagnostics import Refusal

    try:
        return _apply_receipt(path, unit, receipt["verdict"], name, receipt["reviewer"], acceptance=True,
                              commit_guard=guard)
    except Refusal as exc:
        # FIX-661 / DEC-570: a zero-write candidate refusal on a versioned
        # release recheck must point at the registration that already exists,
        # not at another independent release review. The helper verifies the
        # receipt belongs to THIS unit (task, gate, unit); the text is the same
        # sentence loop status returns.
        if (exc.remedy is None and exc.details.get("state_committed") is False
                and exc.details.get("cause_key") in ("candidate_mismatch", "candidate_timeout",
                                                     "candidate_failed")):
            from governance_readers import release_review_next_action

            action, _ = release_review_next_action(root, unit, review_id)
            if action:
                raise Refusal(exc.code, exc.message, cause=exc.cause, remedy=action,
                               details=exc.details) from exc
        raise


def _release_candidate_guard(root, unit_id, gate, binding, receipt, name, unit):
    """FIX-656 v6 (C1): bind the final-pass commit guard to THIS verified receipt.

    Every parameter comes from the same in-memory receipt/binding this call
    already verified — the guard never re-reads the receipt from disk. Returns
    None unless this is exactly the protected write: a G9 verdict that maps to
    passed on a unit carrying a versioned release-recheck marker. The guard
    binding (unit/gate/iteration/attempt) is re-checked against the disk unit
    inside the PARO commit critical section.
    """
    from loop_alignment import _is_protected

    if not _is_protected(unit, gate, _map_result(receipt.get("verdict"))):
        return None
    from loop_alignment import release_candidate_guard

    return release_candidate_guard(root, unit_id=unit_id, gate=gate, iteration=binding.get("iteration"),
                                   attempt=binding.get("attempt"), tree=receipt.get("tree"),
                                   evidence_ref=name)


def _apply_receipt(path, unit, result, name, actor, *, acceptance=False, commit_guard=None):
    unit_id = unit["flow_unit_id"]
    gate = unit["gate_state"]["gate_id"]
    phases = ("plan", "act", "observe", "reflect")
    phase = unit["loop_state"]["agent_phase"]
    for next_phase in phases[phases.index(phase) + 1:]:
        transition = loop_paro_engine.apply_transition(
            unit_id, next_phase, {"evidence_ref": name}, runtime_file=path, event_log=True, actor=actor,
            side_effects=_open_work_guard(unit) if acceptance else None)
        if acceptance:
            _require_acceptance_transition(transition)
        elif not transition.success:
            raise ValueError(transition.reason)
        unit = transition.unit
    outcome = process_gate_result(unit_id, gate, result, actor=actor, evidence_ref=name,
                                  runtime_file=path, event_log=True, verified_native_review=True,
                                  collect_diagnostics=acceptance,
                                  expected_cas_version=unit["loop_state"]["cas_version"] if acceptance else None,
                                  commit_guard=commit_guard)
    if acceptance:
        _require_acceptance_transition(outcome)
    elif not outcome.success:
        raise ValueError(outcome.reason)
    return {"wired": True, "unit": unit_id, "gate": gate, "decision": outcome.decision,
            "status": outcome.status, "reason": outcome.reason, "loop_count": outcome.new_loop_count}


def _reopening_budget(path, state, unit, *, actor):
    from loop_wip_budget import budget_for_runtime

    return loop_admission.evaluate_wip_budget(
        state, unit["loop_state"]["active_loop_tier"], unit_id=unit["flow_unit_id"], actor=actor,
        project_budget=budget_for_runtime(path))


def _commit_reopening(path, state, source, candidate, *, actor, evidence, payload=None, reopening=None):
    """Commit under the caller's CAS lock; a composite caller may validate here and supply its receipt mapping."""
    from cli_diagnostics import Refusal

    unit_id = source["flow_unit_id"]
    previous = source["loop_state"]["cas_version"]
    validate_after_admission = callable(reopening) and _pending_release_review(source)
    if callable(reopening) and not validate_after_admission:
        # A composite acceptance validates eligibility here and collects its confirmed receipt.
        reopening = reopening(state, source)
    budget = _reopening_budget(path, state, source, actor=actor)
    if validate_after_admission:
        # Once the pure WIP evaluation is done, recheck the receipt before any runtime or event write.
        reopening = reopening(state, source)
    if budget.event is None:
        raise ValueError(budget.reason)
    sink, log = loop_paro_engine._resolve_event_log_sink(True, None, path)
    if not budget.admitted:
        receipt = loop_paro_engine._append_with_receipt(sink, log, budget.event)
        detail = loop_paro_engine._transition_diagnostics(unit_id, previous, False, [receipt])
        if detail:
            raise Refusal("command_refused", budget.reason, details=detail)
        raise ValueError(budget.reason)

    phase = loop_event_log.build_event(unit_id, "phase_enter", cas_version=previous + 1, from_version=previous,
                                       actor=actor, to_phase="plan", evidence_ref=evidence, payload=payload)
    intended = loop_paro_engine._updated_runtime_bytes(state, candidate)
    write_error = None
    try:
        loop_paro_engine._atomic_replace_bytes(path, intended)
    except OSError as exc:
        write_error = f"{type(exc).__name__}: {exc}"
        as_json = loop_paro_engine._json_value_text
        committed = None
        readback_error = None
        try:
            observed = as_json(loop_paro_engine._readback_unit(path, unit_id))
            if observed == as_json(_unit(json.loads(intended), unit_id)):
                committed = True
            elif observed == as_json(source):
                committed = False
        except (OSError, ValueError, RecursionError) as read_error:
            readback_error = f"{type(read_error).__name__}: {read_error}"
        if committed is not True:
            detail = loop_paro_engine._transition_diagnostics(unit_id, previous, committed, [], write_error)
            if readback_error:
                detail["readback_error"] = readback_error
            raise Refusal("command_refused", write_error, details=detail) from exc

    receipts = [loop_paro_engine._append_with_receipt(sink, log, event) for event in (budget.event, phase)]
    detail = loop_paro_engine._transition_diagnostics(unit_id, previous, True, receipts, write_error)
    if detail:
        # Interrupt a compound step before it can conceal a partial audit or move past a missing phase.
        raise Refusal("command_refused", "reopening committed with a runtime or event write error", details=detail)
    if reopening is not None:
        reopening.update(unit=unit_id, state_committed=True, from_cas_version=previous,
                         new_cas_version=previous + 1, events=receipts)
    return candidate


def resume(root, unit_id, evidence, actor):
    """Reopen the same gate for rework without certifying its acceptance."""
    from delivery_acceptance import _project_path, _hash_file
    if not actor.strip():
        raise ValueError("a resolution requires an identified actor")
    path = runtime_path(root)
    with loop_event_log._cross_process_lock(path), loop_paro_engine._commit_lock(path):
        state = _payload(path)
        unit = _unit(state, unit_id)
        evidence_path = _project_path(Path(root), evidence)
        digest = _hash_file(evidence_path, nonempty=True)
        resolution = {"evidence": evidence, "sha256": digest, "actor": actor}
        if unit["runtime_status"] != "blocked":
            prior = unit.get("resolution")
            if prior == resolution and unit["runtime_status"] == "active":
                return unit
            raise ValueError("only a blocked unit can resume from a resolution")
        completed = {u["flow_unit_id"] for u in state["flow_units"] if u["runtime_status"] == "completed"}
        blocking = [dep for dep in unit["dependencies"] if dep not in completed]
        if blocking:
            raise ValueError(f"blocked by {len(blocking)} unpassed dependencies: {blocking}")
        candidate = deepcopy(unit)
        loop = candidate["loop_state"]
        version = loop["cas_version"]
        loop.update(active_loop=True, agent_phase="plan", cas_version=version + 1, loop_count=0)
        loop["fuse"]["tripped"] = False
        candidate.update(runtime_status="active", resolution=resolution)
        candidate["gate_state"]["status"] = "pending"
        return _commit_reopening(path, state, unit, candidate, actor=actor, evidence=evidence, payload=resolution)


def _observation(path, unit, data):
    data = {**data, "unit": unit["flow_unit_id"], "gate": unit["gate_state"]["gate_id"],
            "iteration": unit["loop_state"]["loop_count"], "attempt": len(unit.get("gate_history", []))}
    raw = loop_paro_engine._serialize(data)
    digest = hashlib.sha256(raw).hexdigest()
    name = f"loop-evidence/{digest}.json"
    loop_paro_engine._atomic_replace_bytes(path.parent / name, raw)
    return name


def _start_acceptance(path, state, unit, actor, inspect):
    """Validate before any write, then verify the same request in its first-work commit."""
    prepared = inspect(state, unit)
    if prepared.get("replayed"):
        return unit, prepared, None
    receipt = {}

    def check(current, actual):
        if (loop_paro_engine._json_value_text(actual) != loop_paro_engine._json_value_text(unit)
                or inspect(current, actual) != prepared):
            raise ValueError("work or acceptance evidence changed before first work; repeat the check")
        return receipt

    if unit["runtime_status"] == "active" and unit["loop_state"]["cas_version"] > 0:
        with loop_paro_engine._commit_lock(path):
            current = _payload(path)
            actual = _unit(current, unit["flow_unit_id"])
            check(current, actual)
        return actual, prepared, None
    if _pending_recheck(unit):
        active = _admit(path, unit, reopening=check)
        if not receipt:
            raise ValueError("another writer reopened the historical attempt; repeat the check")
        return active, prepared, receipt
    transition = loop_paro_engine.apply_transition(
        unit["flow_unit_id"], "act", runtime_file=path, event_log=True, actor=actor, first_work_check=check)
    _require_acceptance_transition(transition)
    return transition.unit, prepared, receipt


def _require_acceptance_transition(transition):
    from cli_diagnostics import Refusal
    if transition.diagnostics:
        if transition.success and transition.diagnostics.get("cleanup_warning"):
            # FIX-656 v6 (C3): the consumption committed; only the guard's index
            # lock cleanup failed. The refusal must disclose the committed state
            # (details.state_committed) plus the cleanup warning and lock path.
            message = "acceptance work committed; releasing the candidate guard's index lock reported a warning"
        else:
            message = ("acceptance work committed with a runtime or event write error"
                       if transition.success else transition.reason)
        raise Refusal("command_refused", message, details=transition.diagnostics)
    if not transition.success:
        raise ValueError(transition.reason)


@contextmanager
def _after_acceptance_start(receipt):
    """Preserve a confirmed start when a later operation reports failure."""
    try:
        yield
    except (OSError, ValueError, RecursionError) as exc:
        if not receipt:
            raise
        from cli_diagnostics import Refusal
        if isinstance(exc, Refusal):
            exc.details.setdefault("first_work", receipt)
            raise
        raise Refusal("command_refused", str(exc), details={"first_work": receipt}) from exc


def _verify_inputs(root, state, unit):
    if unit["runtime_status"] == "dormant":
        _require_dependencies(root, state, unit)
    else:
        _assert_open(unit)
    command = unit.get("acceptance_command")
    if not command:
        raise ValueError("this unit has no declared executable acceptance")
    if waiting := _unfinished(root, state, unit, children=True):
        raise ValueError(f"unresolved work: {', '.join(waiting)}")
    return {"command": command, "expected_output": unit["expected_output"],
            "gate": unit["gate_state"]["gate_id"], "attempt": len(unit.get("gate_history", [])),
            "proof": loop_revalidation.snapshot(root, unit, loop_revalidation.owner_for(state, unit))}


def verify_command(root, unit_id, timeout_seconds=None):
    from checks.loop_receipts import command_observation_passes

    if timeout_seconds is not None and (type(timeout_seconds) is not int or timeout_seconds <= 0):
        raise ValueError("verify timeout must be a positive integer number of seconds")
    effective_timeout = (_VERIFY_DEFAULT_TIMEOUT_SECONDS
                         if timeout_seconds is None else timeout_seconds)
    timeout_source = "fallback" if timeout_seconds is None else "cli"
    path = runtime_path(root)
    actor = "acceptance-command"
    if not path.exists():
        _unit(_payload(path), unit_id)
    with loop_event_log._cross_process_lock(path):
        state = _payload(path)
        started, inputs, receipt = _start_acceptance(
            path, state, _unit(state, unit_id), actor, lambda state, unit: _verify_inputs(root, state, unit))
    # Independent units may run after this real admission while the external check executes.
    command = inputs["command"]
    with _after_acceptance_start(receipt):
        started_at = time.monotonic()
        timed_out = False
        try:
            run = subprocess.run(command, cwd=root, shell=False, capture_output=True,
                                 timeout=effective_timeout)
            elapsed = time.monotonic() - started_at
            observation = {"command": command, "returncode": run.returncode,
                           "stderr": run.stderr.decode("utf-8", errors="replace")}
            try:
                observation["stdout"] = run.stdout.decode("utf-8")
            except UnicodeDecodeError as exc:
                observation["error"] = f"stdout is not valid UTF-8: {exc}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            elapsed = time.monotonic() - started_at
            timed_out = isinstance(exc, subprocess.TimeoutExpired)
            observation = {"command": command, "error": str(exc)}
        observation["elapsed_seconds"] = round(elapsed, 3)
        observation["timed_out"] = timed_out
        observation["timeout_seconds"] = effective_timeout
        observation["timeout_source"] = timeout_source
        # KI1 item 7: the disclosure threshold is "more than N seconds", so
        # the number rounds DOWN and reads 「N 秒以上」 — round() is
        # half-to-even and printed 120 for 120.0<elapsed<120.5.
        if elapsed > _VERIFY_LONG_RUNNING_DISCLOSURE_SECONDS:
            observation["disclosure"] = (
                f"仍在运行、已用时 {int(elapsed)} 秒以上")
        if timed_out:
            limit = (f"兜底值 {effective_timeout} 秒" if timeout_source == "fallback"
                     else f"命令行 --timeout {effective_timeout} 秒")
            observation["disclosure"] = (
                f"到时未见结果，已用时 {int(elapsed)} 秒以上；超时判定使用{limit}")
        observation["expected_output"] = inputs["expected_output"]
        with loop_event_log._cross_process_lock(path):
            with loop_paro_engine._commit_lock(path):
                state = _payload(path)
                unit = _unit(state, unit_id)
                _assert_open(unit)
                current = _verify_inputs(root, state, unit)
                if inputs["proof"] != current["proof"]:
                    raise ValueError("candidate or scope changed during acceptance; rerun the declared check")
                if inputs != current or started["loop_state"]["cas_version"] != unit["loop_state"]["cas_version"]:
                    raise ValueError("work changed during acceptance; repeat the check on the current attempt")
                if inputs["proof"]:
                    observation["outcome_check"] = inputs["proof"]
                name = _observation(path, unit, observation)
            result = "APPROVED" if command_observation_passes(observation) else "NEEDS_CHANGE"
            receipt = _apply_receipt(path, unit, result, name, actor, acceptance=True)
            receipt["elapsed_seconds"] = observation["elapsed_seconds"]
            receipt["timed_out"] = observation["timed_out"]
            receipt["timeout_seconds"] = observation["timeout_seconds"]
            receipt["timeout_source"] = observation["timeout_source"]
            if "disclosure" in observation:
                receipt["disclosure"] = observation["disclosure"]
            return receipt


def _delivery_inputs(root, state, unit, ordinary_only):
    from checks.loop_receipts import verify_attempt
    from delivery_acceptance import evaluate_delivery_acceptance
    unit_id = unit["flow_unit_id"]
    path = runtime_path(root)
    history = unit.get("gate_history", [])
    pending = unit["runtime_status"] == "dormant"
    can_replay = any(row["actor"] == "delivery-acceptance" for row in history)
    if pending and not can_replay:
        _require_dependencies(root, state, unit)
    gate = unit["gate_state"]["gate_id"]
    if ordinary_only and unit.get("delivery_goal"):
        raise ValueError("bound goals must use their authorized host acceptance action")
    if not (unit.get("product_goal") or unit.get("delivery_goal")):
        raise ValueError("unit is not bound to a delivery goal")
    if gate not in ("G6", "G7", "G9"):
        raise ValueError(f"{unit_id}: product is registered; complete the current {gate} review first. "
                         f"Use loop status --unit {unit_id} --json to see the next action.")
    result = (loop_revalidation.product_result(root, unit) if unit.get("product_goal") else
              evaluate_delivery_acceptance(Path(root), goal_id=unit["delivery_goal"], required=True))
    verdict = result.get("receipt_verdict")
    if unit.get("release_version") and gate == "G9" and verdict == "PASS":
        raise ValueError("a release requires its independent designated review")
    if verdict not in ("PASS", "FAIL") or result.get("contract_sha256") != (
            unit.get("product_contract_sha256") or unit.get("delivery_contract_sha256")):
        raise ValueError("delivery acceptance: " + ", ".join(result["issues"] or ["goal contract changed"]))
    if proof := loop_revalidation.snapshot(root, unit, loop_revalidation.owner_for(state, unit), product=result):
        result["outcome_check"] = proof
    for attempt, prior in reversed(list(enumerate(history))):
        if prior["actor"] != "delivery-acceptance":
            continue
        verify_attempt(Path(root), unit, prior, attempt)
        evidence = json.loads((path.parent / prior["evidence_ref"]).read_bytes())
        if evidence["receipt_sha256"] == result["receipt_sha256"] and (
            verdict == "FAIL" or unit["runtime_status"] == "completed"
        ):
            return {"unit": unit_id, "gate": prior["gate"], "decision": prior["decision"], "replayed": True}
    if pending:
        if can_replay:
            _require_dependencies(root, state, unit)
    else:
        _assert_open(unit)
    if verdict == "PASS" and (waiting := _unfinished(root, state, unit, children=True)):
        raise ValueError(f"unresolved work: {', '.join(waiting)}")
    return result


def accept_delivery(root, unit_id, *, ordinary_only=False):
    """Apply witnessed product acceptance and route failures back to the responsible loop."""
    path = runtime_path(root)
    actor = "delivery-acceptance"
    if not path.exists():
        _unit(_payload(path), unit_id)
    first_work = None
    with loop_event_log._cross_process_lock(path):
        while True:
            with _after_acceptance_start(first_work):
                state = _payload(path)
                unit, result, receipt = _start_acceptance(
                    path, state, _unit(state, unit_id), actor,
                    lambda state, unit: _delivery_inputs(root, state, unit, ordinary_only))
                if result.get("replayed"):
                    return result
            first_work = first_work or receipt
            with _after_acceptance_start(first_work):
                with loop_paro_engine._commit_lock(path):
                    state = _payload(path)
                    current = _unit(state, unit_id)
                    fresh = _delivery_inputs(root, state, current, ordinary_only)
                    if fresh.get("replayed"):
                        return fresh
                    _assert_open(current)
                    if (unit["loop_state"]["cas_version"] != current["loop_state"]["cas_version"]
                            or fresh != result):
                        raise ValueError("work or delivery evidence changed before observation; repeat the check")
                    name = _observation(path, current, fresh)
                verdict = "APPROVED" if result["receipt_verdict"] == "PASS" else "NEEDS_CHANGE"
                outcome = _apply_receipt(path, unit, verdict, name, actor, acceptance=True)
                if outcome["decision"] != "advance":
                    return outcome
                # Revalidate the actual repair gate and product bytes on the next pass.
