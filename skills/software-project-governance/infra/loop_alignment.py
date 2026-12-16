"""Original task acceptance, local scope and evidenced changes to a root contract.

Module layout (FIX-663 N9; splitting this module is registered as 0.104+
technical debt, not done in the 0.103.2 patch):

  * intake and root-contract helpers (declaration/view/adopt),
  * product binding and delivery preflights,
  * release recheck, review drift and the recheck signoff validation,
  * FIX-656 release-candidate guard primitives (lock, index identity,
    categorized git comparison),
  * loop commands (recheck/revise/activate_recheck).
"""

import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from delivery_acceptance import _contract, _hash_file, _json_object, _project_path, CONTRACT


__all__ = [
    "AUTHORITY_UNSPECIFIED",
    "AUTHORITY_UNSPECIFIED_MESSAGE",
    "ID",
    "CONTRACT",
    "GuardRefusal",
    "INDEX_LOCK_MAGIC",
    "GUARD_COMPARE_TIMEOUT",
    "GUARD_MAPPED_PASSED",
    "INDEX_REPLACE_ATTEMPTS",
    "StatusProductFrontiers",
    "TECHNICAL_LINKAGE_REMEDY",
    "acceptance_successors",
    "activate_recheck",
    "adopt",
    "authority_exit_remedy",
    "authority_unspecified",
    "authority_value",
    "bind_product",
    "candidate_matches_index",
    "continue_child",
    "criteria_ok",
    "current_criteria",
    "declaration",
    "evidence_issue",
    "product_context",
    "recheck",
    "release_candidate_guard",
    "revise",
    "root_unit",
    "scope_successors",
    "shape_issue",
    "validate_release_recheck_review",
    "view",
]


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}\Z")

#: FIX-679: an admission without a designated person records this string, never
#: null. Historical units have no key and read the same value.
AUTHORITY_UNSPECIFIED = "未指定"
#: FIX-694: the technical-linkage exit shared by the authority refusal and the help texts.
TECHNICAL_LINKAGE_REMEDY = (
    "技术联动无需用户授权，也不改根契约：由协调者用 decision-append 把技术决定记为决定记录，"
    "经独立复核；任务行在下一次状态迁移时用 task-row-update --refs governance_id:<决定号> 引用它，"
    "没有待迁移时决定记录本身即为留痕；在进度摘要披露。技术联动可补充取证入口或证据路径，"
    "不改单元的固定验收命令；固定验收命令的变更按 core/lifecycle.md:45 另建获授权单元；"
    "不手工改行，不写自由文本约束字段。")
AUTHORITY_UNSPECIFIED_MESSAGE = (
    "this unit was admitted without a designated authority; record the user's decision and "
    "re-intake with --authority <name>, or revise only counterevidence under the original acceptance. "
    + TECHNICAL_LINKAGE_REMEDY)


def authority_unspecified(value):
    """Missing, blank/padded and the explicit marker all read as an unspecified authority."""
    return not isinstance(value, str) or not value.strip() or value.strip() == AUTHORITY_UNSPECIFIED


def authority_value(value):
    """The normalized recorded authority: blank/marker -> exact marker, names stripped."""
    if not isinstance(value, str):
        return AUTHORITY_UNSPECIFIED
    return value.strip() or AUTHORITY_UNSPECIFIED


def authority_exit_remedy(unit_id):
    """The three exits shared by the revision refusal and the existing-contract remedy."""
    return ('Record the user\'s decision and re-intake with a designated authority: '
            'loop start --unit <new> --authority <person> --acceptance "<acceptance>"; '
            'otherwise revise only counterevidence under the original acceptance: '
            f'loop revise --unit {unit_id} --evidence <revision-file>. '
            + TECHNICAL_LINKAGE_REMEDY)


def criteria_ok(value):
    return isinstance(value, dict) and bool(value) and all(
        isinstance(key, str) and ID.fullmatch(key) and isinstance(label, str) and label.strip()
        for key, label in value.items())


def root_unit(unit, by_id):
    while source := (unit.get("parent_unit_id") or unit.get("continues_contract")):
        unit = by_id[source]
    return unit


def current_criteria(unit):
    criteria = dict(unit["root_contract"]["criteria"])
    for event in unit.get("contract_revisions", []):
        if event["kind"] == "authorization":
            criteria.update(event["criteria"])
    return criteria


# ── Intake: root contract, adoption and scoped children ────────────────────
def declaration(root, definition, context, intake, criteria, scope, enclosing, by_id, product_goal, authority, scope_artifact):
    """Freeze a new root or scope a child. Historical declarations are not rewritten."""
    uid = definition["flow_unit_id"]
    if authority is not None and not isinstance(authority, str):
        raise ValueError("revision authority must name the user or project-designated decision maker")
    if enclosing:
        if (criteria is not None or product_goal
                or (authority is not None and not authority_unspecified(authority))):
            raise ValueError("declare product criteria on the root and use --criterion on its child")
        owner = root_unit(enclosing, by_id)
        if scope and ("root_contract" not in owner or not set(scope) <= current_criteria(owner).keys()):
            raise ValueError("child scope must name existing root criteria")
        fields = {"criterion_scope": sorted(set(scope))} if scope else {}
        if scope_artifact:
            if not scope:
                raise ValueError("a scoped candidate requires --criterion")
            from delivery_acceptance import _project_path_parts
            _project_path_parts(scope_artifact)
            fields["scope_artifact"] = scope_artifact
        return fields
    if scope or scope_artifact:
        raise ValueError("declare root criteria with --criteria, or set --criterion on a child")
    if product_goal:
        if definition.get("release_version") and definition.get("delivery_goal"):
            raise ValueError("a bound delivery and a release have different exits")
        try:
            contract_path = _project_path(Path(root), CONTRACT)
        except FileNotFoundError:
            if not criteria_ok(criteria):
                raise ValueError(f"create {CONTRACT} or register named criteria with --criteria before binding the product")
            contract_path = None
        contract, digest = (_contract(contract_path) if contract_path is not None else
                            (dict(goal_id=product_goal, release_version=definition.get("release_version"),
                                  criteria=criteria), None))
        if (contract["goal_id"] != product_goal or
                definition.get("release_version") not in (None, contract["release_version"])):
            raise ValueError("product acceptance contract belongs to another goal or release")
        if criteria is not None and criteria != contract["criteria"]:
            raise ValueError("root criteria must match the product's frozen criteria")
        criteria = contract["criteria"]
        requested = None if authority_unspecified(authority) else authority_value(authority)
        recorded = contract.get("authority")
        if requested and recorded is not None and requested != authority_value(recorded):
            raise ValueError("revision authority differs from the original product contract")
        authority = requested if requested is not None else recorded
    if criteria is not None and not criteria_ok(criteria):
        raise ValueError("criteria must map stable criterion IDs to nonempty acceptance conditions")
    acceptance = intake.get("acceptance") or definition["acceptance"]
    if intake.get("acceptance") and definition["acceptance"] != acceptance:
        raise ValueError("registered root acceptance cannot be replaced by a local check; create a child unit")
    source = context or {"basis": definition["goal"], "source": "unit-goal"}
    fields = {"root_contract": {
        "unit": uid, "intent": source["basis"], "source": source["source"],
        "acceptance": acceptance, "criteria": criteria or {"acceptance": acceptance},
    }}
    if product_goal:
        fields.update(product_goal=product_goal, product_contract_sha256=digest)
    # FIX-679: every new root records the field; blank/whitespace and a padded
    # marker collapse to the exact string, a designated name is stripped.
    fields["root_contract"]["authority"] = authority_value(authority)
    return fields


def view(owner):
    frozen = owner.get("root_contract")
    if not frozen:
        return None
    revisions = owner.get("contract_revisions", [])
    # FIX-679: a historical contract without the key projects the unspecified
    # string; blank/padded markers and padded names read the normalized value.
    return dict(frozen, authority=authority_value(frozen.get("authority")),
                criteria=current_criteria(owner), original_criteria=frozen["criteria"],
                revision=len(revisions), revisions=revisions, provenance="project-recorded source")


def adopt(root, declaration, previous, intent, source):
    if (previous.get("root_contract") or previous.get("continues_contract") or not source or not intent
            or "root_contract" not in declaration):
        raise ValueError("adoption requires a separate new root, an older unit, explicit user intent and --intent-source")
    path = _project_path(Path(root), source)
    digest = _hash_file(path, nonempty=True)
    if intent not in path.read_text(encoding="utf-8"):
        raise ValueError("the stated intent must occur in the supplied source")
    declaration["root_contract"].update(adopted_from=previous["flow_unit_id"], source_evidence=source,
                                        source_sha256=digest, source="confirmed at adoption")


class StatusProductFrontiers:
    """Capture the matching product frontiers while status checks the product's own evidence."""
    def __init__(self, units):
        self.units = units
        self.frontiers = {}


def product_context(root, goal, digest, artifact, *, release=False, prerequisites=True):
    """Discover amendments to this exact product when a host uses a preflight directly."""
    from loop_workflow import _payload, runtime_path
    scan = prerequisites if isinstance(prerequisites, StatusProductFrontiers) else None
    if scan is None:
        path = runtime_path(root)
        if not path.is_file():
            return None
        units = _payload(path)["flow_units"]
    else:
        units = scan.units
    owners = [u for u in units if u.get("product_goal") == goal and u.get("root_contract")]
    matching = [u for u in owners if u.get("product_contract_sha256") == digest]
    if not matching and any(release or u.get("contract_revisions") or u.get("product_contract_sha256") is None
                            for u in owners):
        raise ValueError("current product contract digest differs from the amended root")
    contexts = [u for u in matching if u.get("contract_revisions")]
    if len(contexts) > 1:
        raise ValueError("multiple amended roots claim the current product contract")
    if matching:
        from loop_revalidation import active_decisions, selected_candidate_issue
        from loop_workflow import _unfinished
        by_id = {unit["flow_unit_id"]: unit for unit in units}
        owner_ids = {unit["flow_unit_id"] for unit in matching}
        historical = acceptance_successors(units)
        for uid, following in historical.items():
            if (len(following) > 1 and by_id[uid].get("product_goal")
                    and root_unit(by_id[uid], by_id)["flow_unit_id"] in owner_ids):
                raise ValueError(f"{uid}: ambiguous product continuations")
        for unit in units:
            owner = root_unit(unit, by_id)
            if unit["flow_unit_id"] not in historical and owner["flow_unit_id"] in owner_ids:
                child = bool(unit.get("parent_unit_id"))
                if issue := selected_candidate_issue(root, unit, product_artifact=None if child else artifact):
                    raise ValueError(issue)
                # A continuation replaces a route only through its own explicit
                # selection. Merely opening another unit cannot discard a pin.
                covered = {key for entry in active_decisions(unit) for key in entry["criteria"]}
                predecessor = unit
                while previous := predecessor.get("continues_contract"):
                    predecessor = by_id[previous]
                    inherited = [entry for entry in active_decisions(predecessor)
                                 if not set(entry["criteria"]) <= covered]
                    if issue := selected_candidate_issue(root, predecessor, product_artifact=artifact, decisions=inherited):
                        raise ValueError(issue)
                    covered.update(key for entry in active_decisions(predecessor) for key in entry["criteria"])
                # The same iterative prerequisite walk is used by native acceptance.
                # Only product frontiers start it; their dependencies include history.
                if scan is not None and not child:
                    scan.frontiers[unit["flow_unit_id"]] = unit
                elif prerequisites and not child:
                    if waiting := _unfinished(root, {"flow_units": units}, unit, children=True):
                        raise ValueError(f"unresolved work: {', '.join(waiting)}")
    return contexts[0] if contexts else None


def continue_child(previous, *, parent, scope, candidate, tier, gate, acceptance, command, expected):
    """Carry the child's verifier as well as its place within the root delivery."""
    requested = dict(parent_unit_id=parent, criterion_scope=sorted(set(scope)) if scope else None,
                     scope_artifact=candidate, entry_tier=tier, entry_gate=gate, acceptance=acceptance,
                     acceptance_command=command, expected_output=expected)
    if any(value is not None and value != previous.get(key) for key, value in requested.items()):
        raise ValueError("a child continuation must retain its parent, criterion scope, candidate and acceptance operation")
    return (previous["parent_unit_id"], previous.get("criterion_scope", []), previous.get("scope_artifact"),
            previous["entry_gate"], previous["acceptance"], previous.get("acceptance_command"), previous.get("expected_output"))


def scope_successors(units):
    successors = {}
    for unit in units:
        if previous := unit.get("continues_scope"):
            successors.setdefault(previous, []).append(unit["flow_unit_id"])
    return successors


def acceptance_successors(units):
    """Historical observations remain signed; only lineage frontiers select today's route."""
    successors = scope_successors(units)
    for unit in units:
        if previous := unit.get("continues_contract"):
            successors.setdefault(previous, []).append(unit["flow_unit_id"])
    return successors


def _revision_shape(event):
    required = ("id", "kind", "unit", "base_revision", "actor", "reason", "criteria")
    if not isinstance(event, dict) or not all(key in event for key in required):
        return False
    return (isinstance(event["id"], str) and ID.fullmatch(event["id"])
            and event["kind"] in ("authorization", "counterevidence")
            and type(event["base_revision"]) is int and event["base_revision"] >= 0
            and all(isinstance(event[key], str) and event[key].strip() for key in ("actor", "reason", "unit"))
            and criteria_ok(event["criteria"]))


def shape_issue(unit, by_id):
    frozen = unit.get("root_contract")
    scope = unit.get("criterion_scope")
    if "continues_scope" in unit:
        previous = unit["continues_scope"]
        origin = by_id.get(previous) if isinstance(previous, str) else None
        if (not origin or previous != unit.get("previous_unit_id") or not unit.get("parent_unit_id")
                or any(unit.get(k) != origin.get(k) for k in ("parent_unit_id", "criterion_scope", "scope_artifact",
                                                               "acceptance", "acceptance_command", "expected_output"))):
            return "invalid scoped continuation: parent, criterion or acceptance operation changed"
    if ("product_goal" in unit or "product_contract_sha256" in unit) and (
            not isinstance(unit.get("product_goal"), str) or not ID.fullmatch(unit["product_goal"])
            or ("product_contract_sha256" not in unit or (unit["product_contract_sha256"] is not None
                and not re.fullmatch(r"[0-9a-f]{64}", str(unit["product_contract_sha256"]))))
            or unit.get("delivery_goal") not in (None, unit["product_goal"])
            or (not frozen and not unit.get("continues_contract"))):
        return "invalid product goal or frozen contract digest"
    if "continues_contract" in unit and (
            not isinstance(unit["continues_contract"], str) or unit["continues_contract"] not in by_id
            or not unit.get("previous_unit_id") or unit.get("parent_unit_id") or frozen
            or unit["continues_contract"] != unit.get("previous_unit_id")):
        return "invalid continuation of the preceding contract"
    if "recheck" in unit:
        checkpoint = unit["recheck"]
        if (not isinstance(checkpoint, dict) or type(checkpoint.get("attempt")) is not int
                or not isinstance(checkpoint.get("evidence"), str)
                or ("release_review_sha256" in checkpoint
                    and not re.fullmatch(r"[0-9a-f]{64}", str(checkpoint["release_review_sha256"])))):
            return "invalid recheck marker"
    if "root_contract" in unit and (not isinstance(frozen, dict) or unit.get("parent_unit_id") or
            frozen.get("unit") != unit["flow_unit_id"] or not criteria_ok(frozen.get("criteria")) or
            any(not isinstance(frozen.get(k), str) or not frozen[k].strip() for k in ("intent", "source", "acceptance"))):
        return "invalid frozen root contract"
    if scope is not None and (not unit.get("parent_unit_id") or not isinstance(scope, list) or not scope
            or any(not isinstance(k, str) or not ID.fullmatch(k) for k in scope)):
        return "invalid child criterion scope"
    if "contract_revisions" not in unit:
        return None
    events = unit["contract_revisions"]
    if not isinstance(events, list) or not frozen:
        return "invalid contract revisions"
    seen = set()
    criteria = dict(frozen["criteria"])
    for n, event in enumerate(events):
        if (not _revision_shape(event) or event["base_revision"] != n or event["id"] in seen
                or event["unit"] != unit["flow_unit_id"] or not isinstance(event.get("evidence"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(event.get("sha256", "")))
                or type(event.get("attempt")) is not int or event["attempt"] < 0):
            return "invalid revision identity, evidence or sequence"
        if event["kind"] == "counterevidence" and any(criteria.get(k) != v for k, v in event["criteria"].items()):
            return "counterevidence cannot replace accepted criteria"
        criteria.update(event["criteria"])
        seen.add(event["id"])
    return None


def bind_product(root, unit_id):
    from loop_workflow import _payload, _unit, runtime_path
    import loop_event_log
    import loop_paro_engine

    path = runtime_path(root)
    with loop_event_log._cross_process_lock(path), loop_paro_engine._commit_lock(path):
        state = _payload(path)
        unit = _unit(state, unit_id)
        contract, digest = _contract(_project_path(Path(root), CONTRACT))
        frozen = unit.get("root_contract") or {}
        if (not unit.get("product_goal") or contract["goal_id"] != unit["product_goal"]
                or contract["criteria"] != frozen.get("criteria") or unit.get("release_version") not in (None, contract["release_version"])
                or (contract.get("authority") is not None
                    and authority_value(contract["authority"]) != authority_value(frozen.get("authority")))):
            raise ValueError("product must match the originally declared goal, criteria, authority and release")
        if unit.get("product_contract_sha256") == digest:
            return unit
        if unit.get("product_contract_sha256") is not None:
            raise ValueError("the registered product contract has already been bound to different bytes")
        unit["product_contract_sha256"] = digest
        loop_paro_engine._atomic_replace_bytes(path, loop_paro_engine._serialize(state))
        return unit


def _response(root, event):
    response = event.get("response")
    if (not isinstance(response, dict) or set(response) != {"message_id", "source", "sha256", "quote"}
            or not all(isinstance(v, str) and v.strip() for v in response.values())):
        raise ValueError("authorization requires a source message ID, original response file, digest and exact quote")
    path = _project_path(Path(root), response["source"])
    if (_hash_file(path, nonempty=True) != response["sha256"]
            or response["quote"] not in path.read_text(encoding="utf-8")):
        raise ValueError("the original response or quoted authorization differs from its source")


def _authorization(root, owner, event, digest, decision):
    from decision_repository import read_snapshot
    from governance_store import StoreError
    from loop_workflow import _LoopDiagnostic

    if not isinstance(decision, str) or not re.fullmatch(r"DEC-\d+", decision):
        raise ValueError("an authorized revision requires a registered decision ID")
    authority = owner["root_contract"].get("authority")
    if authority_unspecified(authority):
        raise _LoopDiagnostic("command_refused", "authority_unspecified",
                              AUTHORITY_UNSPECIFIED_MESSAGE,
                              authority_exit_remedy(owner["flow_unit_id"]))
    if authority_value(authority) != authority_value(event["actor"]):
        raise ValueError("only the originally designated authority can authorize the revision")
    _response(root, event)
    try:
        snapshot = read_snapshot(Path(root) / ".governance")
    except StoreError as exc:
        raise ValueError(f"cannot verify revision authorization: {exc}") from exc
    matches = [r for r in snapshot["records"] if r["id"] == decision]
    if len(matches) != 1 or matches[0]["decider"] != event["actor"] or digest not in matches[0]["content"]:
        raise ValueError("authorization must match the decision maker and the approved evidence SHA-256")
    return dict(decision=decision, decider=event["actor"], content=matches[0]["content"],
                provenance="project-recorded decision and quoted response", identity_verification="outside local verifier")


def evidence_issue(root, owner):
    frozen = owner.get("root_contract") or {}
    if frozen.get("adopted_from"):
        try:
            if _hash_file(_project_path(Path(root), frozen["source_evidence"]), nonempty=True) != frozen["source_sha256"]:
                return "the newly confirmed intent's source has changed"
        except (KeyError, ValueError, OSError) as exc:
            return f"the adoption source is unavailable: {exc}"
    for event in owner.get("contract_revisions", []):
        try:
            path = _project_path(Path(root), event["evidence"])
            if _hash_file(path, nonempty=True) != event["sha256"]:
                return f"revision {event['id']}: evidence changed"
            original = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_json_object)
            if not isinstance(original, dict) or any(event.get(k) != v for k, v in original.items()):
                return f"revision {event['id']}: state differs from original evidence"
            if event["kind"] == "authorization":
                _response(root, event)
        except (OSError, TypeError, ValueError) as exc:
            return f"revision {event['id']}: {exc}"
    return None


def activate_recheck(path, unit, *, for_work=False, reopening=None):
    """Reopen an existing exit at its next CAS version, preserving every prior receipt."""
    from copy import deepcopy
    import loop_paro_engine
    from loop_workflow import _assert_open, _commit_reopening, _payload, _require_dependencies, _unit

    with loop_paro_engine._commit_lock(path):
        state = _payload(path)
        current = _unit(state, unit["flow_unit_id"])
        marker = current.get("recheck")
        if (not isinstance(marker, dict) or not isinstance(marker.get("evidence"), str)
                or not marker["evidence"].strip()
                or loop_paro_engine._json_value_text(marker) != loop_paro_engine._json_value_text(unit.get("recheck"))):
            raise ValueError("historical recheck evidence changed before activation")
        if current["runtime_status"] == "active":
            if for_work:
                _assert_open(current)
                _require_dependencies(path.parent.parent, state, current)
            return current
        version = current["loop_state"].get("cas_version")
        if (current["runtime_status"] != "dormant" or type(version) is not int or version <= 0
                or version != unit["loop_state"].get("cas_version") or not current["gate_history"]
                or type(marker.get("attempt")) is not int or marker["attempt"] != len(current["gate_history"])
                or current["gate_history"][-1]["decision"] != "exit"):
            raise ValueError("historical recheck state changed before activation")
        _require_dependencies(path.parent.parent, state, current)
        candidate = deepcopy(current)
        candidate["loop_state"].update(active_loop=True, agent_phase="plan", cas_version=version + 1)
        candidate["runtime_status"] = "active"
        return _commit_reopening(path, state, current, candidate, actor="contract-recheck",
                                 evidence=marker["evidence"], reopening=reopening)


def _reopen(unit, evidence):
    if unit["runtime_status"] == "completed":
        unit["recheck"] = {"attempt": len(unit["gate_history"]), "evidence": evidence}
        unit["runtime_status"] = "dormant"
        unit["gate_state"]["status"] = "pending"
        unit["loop_state"]["agent_phase"] = "plan"


def _historical_release_review(root, unit, item, attempt):
    from checks.loop_receipts import checked_review_ledger, review_events, review_id_from_ref, verify_attempt

    review_id = review_id_from_ref(item["evidence_ref"])
    if (not review_id or item["gate"] != "G9" or item["decision"] != "exit"
            or item["result"] not in ("APPROVED", "APPROVED_WITH_NOTES")):
        return None
    ledger = checked_review_ledger(root)
    binding = verify_attempt(root, unit, item, attempt, ledger=ledger)
    if (not unit.get("release_reviewer") or binding.get("release_version") != unit["release_version"]
            or binding.get("release_reviewer") != unit["release_reviewer"]
            or item["actor"] != unit["release_reviewer"]):
        return None
    event, = review_events(ledger, review_id)
    return event["payload"]


def _complete_file_pins(review):
    """Enumerate original bindings, including entries the live parser cannot read."""
    from review_record import _GIT_OID

    pins = {}
    for item in review["bindings"]:
        path, blob, mode = item["path"], item["hash"], item.get("mode")
        if (not path or path in pins or "\n" in path or "\r" in path or not re.fullmatch(_GIT_OID, blob)
                or mode not in ("000000", "100644", "100755", "120000", "160000")
                or (mode == "000000") != (set(blob) == {"0"})):
            return None
        pins[path] = (blob, mode)
    return pins


# ── Release recheck: drift, signoff and current-tree validation ────────────
class _DriftUnverified(Exception):
    """The reviewed tree cannot be compared with the staged candidate.

    FIX-660: a git failure or a categorized non-quiet outcome is NOT a drift.
    The caller keeps the unit closed and reports "cannot be verified" instead
    of reopening or allowing anything through.
    """


def _cached_tree_differs(root, tree):
    """Compare the current Git index with one reviewed tree (FIX-660 N01).

    Uses the one categorized comparison (``_git_checked``): ``match`` → no
    difference; ``mismatch`` (rc 1) → the staged candidate differs;
    ``failed``/``timeout`` → raise :class:`_DriftUnverified` so the caller
    keeps the closed state instead of guessing.
    """
    verdict = candidate_matches_index(root, tree)
    if verdict == "match":
        return False
    if verdict == "mismatch":
        return True
    raise _DriftUnverified(f"the reviewed tree comparison returned {verdict}")


def _reviewed_tree(root, receipt):
    """The tree recorded by the original signoff, or ``commit^{tree}``."""
    from review_record import _GIT_OID

    tree = receipt.get("tree")
    if isinstance(tree, str) and re.fullmatch(_GIT_OID, tree):
        return tree
    commit = receipt.get("commit")
    if not isinstance(commit, str) or not re.fullmatch(_GIT_OID, commit):
        raise _DriftUnverified("the original receipt has no reviewed tree or commit")
    status, code, out, err = _git_checked(root, "rev-parse", "--verify", commit + "^{tree}")
    if status != "ok" or code != 0 or not re.fullmatch(_GIT_OID, out.strip()):
        raise _DriftUnverified(f"cannot resolve the reviewed tree: {status} {err}".strip())
    return out.strip()


def _release_review_drift(root, unit, item, attempt, binding=None):
    from checks.loop_receipts import review_id_from_ref
    from review_record import _GIT_OID, verify_review_trust

    if binding is None or not _versioned_g9_exit(unit, item, binding):
        return None
    ref = item["evidence_ref"]
    gate = unit["gate_state"]
    if gate["status"] != "passed" or gate.get("evidence_refs", [])[-1:] != [ref] or not review_id_from_ref(ref):
        return None
    path = _project_path(Path(root), ".governance/" + ref)
    digest = _hash_file(path, nonempty=True)
    receipt = _historical_release_review(root, unit, item, attempt)
    if not receipt or not re.fullmatch(_GIT_OID, receipt["commit"]) or not (pins := _complete_file_pins(receipt)):
        return None
    expected = {("report_sha256", None, receipt["report_sha256"]), ("snapshot_commit", None, receipt["commit"])}
    if tree := receipt.get("tree"):
        expected.add(("snapshot_tree", None, tree))
    for name, (blob, mode) in pins.items():
        expected.update((("snapshot_bind", name, blob), ("snapshot_mode", name, mode)))
    trust = verify_review_trust(path, repo_root=root)
    checks = trust["checks"]
    actual = {(check["check"], check.get("path"), check["pinned"]) for check in checks}
    if (len(checks) != len(expected) or actual != expected
            or _hash_file(path, nonempty=True) != digest):
        return None
    drift = [check for check in checks if check["state"] != "match"]
    if trust["verdict"] == "CONFLICT" and drift and all(
            check["state"] == "mismatch" and check["check"] in ("snapshot_bind", "snapshot_mode") for check in drift):
        return digest
    if drift:
        return None
    # Second drift class (FIX-660): every original pin still matches, but the
    # staged candidate now carries a tree outside the reviewed scope. Reopen so
    # the release check can demand a fresh full signoff of that tree; a git
    # failure keeps the unit closed ("cannot be verified").
    try:
        if _cached_tree_differs(root, _reviewed_tree(root, receipt)):
            return digest
    except _DriftUnverified:
        return None
    return None


def validate_release_recheck_review(root, unit, gate, binding, review, *, consumed_ref=None):
    """Require a fresh full signoff over the current candidate after release-binding drift."""
    marker = unit.get("recheck", {})
    digest = marker.get("release_review_sha256")
    if gate != "G9" or not digest:
        return

    from review_record import _GIT_OID

    history = unit["gate_history"]
    original_attempt = marker["attempt"] - 1
    current_attempt = len(history) - (consumed_ref is not None)
    if (not 0 <= original_attempt < current_attempt or binding.get("attempt") != current_attempt
            or not unit.get("release_version") or not unit.get("release_reviewer")
            or binding.get("release_version") != unit["release_version"]
            or binding.get("release_reviewer") != unit["release_reviewer"]):
        raise ValueError("release recheck requires a new review for the current G9 attempt, version and reviewer")
    if not review or review.get("scope") != "full":
        raise ValueError("release recheck requires a new full review")
    if consumed_ref is not None:
        last = history[current_attempt]
        if (last["evidence_ref"] != consumed_ref or last["gate"] != gate or last["decision"] != "exit"
                or last["iteration"] != binding.get("iteration") or last["result"] != review["verdict"]
                or last["actor"] != review["reviewer"]):
            raise ValueError("release recheck requires the consumed review for the current G9 exit")
    item = history[original_attempt]
    if item["evidence_ref"] != marker["evidence"]:
        raise ValueError("release recheck evidence no longer identifies the original G9 exit")
    path = _project_path(Path(root), ".governance/" + marker["evidence"])
    original = _historical_release_review(root, unit, item, original_attempt)
    if not original or _hash_file(path, nonempty=True) != digest:
        raise ValueError("release recheck evidence differs from the original G9 exit")
    original_pins, new_pins = _complete_file_pins(original), _complete_file_pins(review)
    if not original_pins or not new_pins or not original_pins.keys() <= new_pins.keys():
        raise ValueError("release recheck requires verified coverage of all original file bindings")
    commit = review.get("commit", "")
    tree = review.get("tree", "")
    resolved_commit = _git_checked(root, "rev-parse", "--verify", commit + "^{commit}") if commit else None
    tree_type = _git_checked(root, "cat-file", "-t", tree) if tree else None
    if (not re.fullmatch(_GIT_OID, commit) or resolved_commit[:2] != ("ok", 0)
            or resolved_commit[2].strip() != commit
            or not re.fullmatch(_GIT_OID, tree) or tree_type[:2] != ("ok", 0)
            or tree_type[2].strip() != "tree"
            or candidate_matches_index(root, tree) != "match"):
        raise ValueError("release recheck requires a signed current Git candidate tree")


# ═══════════════════════════════════════════════════════════════════════════
# FIX-656 v6 — release candidate guard primitives (final G9 pass commit).
#
# The guard protects exactly one write: the atomic runtime replacement that
# consumes a versioned release recheck's passing G9 review. Before that
# replacement commits, the guard takes the current worktree's Git index lock
# (innermost lock, single attempt, never waits), re-checks under the lock that
# the staged candidate still matches the reviewed tree, and releases only after
# the replacement (or its read-back) finished. Mismatch, comparison failure,
# timeout, a busy index and an unresolvable index identity all refuse the
# consumption fail-closed; the registration and every already-durable write are
# preserved and the same registration can retry via `loop gate`.
#
# Lock order (innermost last): review-record lock (entry A) → runtime
# cross-process lock → runtime .cas commit lock → thread lock → index.lock.
# The index lock is a Git lockfile (single O_CREAT|O_EXCL, no flock/bytes
# lock): every Git index writer in the same worktree observes it.
#
# Explicit hold budget (C5): the guarded segment holds index.lock for at most
# one diff-index comparison (timeout GUARD_COMPARE_TIMEOUT seconds) plus one
# atomic runtime replacement (retry budget INDEX_REPLACE_ATTEMPTS with the
# loop_paro_engine backoff, ≈8.2 s worst case) plus the lock's own bounded
# unlink retry. Nothing else may run while the lock is held: no governance
# lock acquisition, no event append, no evidence verification that could
# trigger clean filters, FSMonitor or network prefetch.
#
# Authorized orphan-lock cleanup (design review §5; an operator performs these
# steps by hand — the guard never deletes a lock it did not create):
#   1. Confirm no Git write process and no in-flight gate consumption is
#      running in this worktree.
#   2. Inspect <index>.lock: a guard lock carries the magic line
#      "SPG release-candidate guard index lock v6" plus pid/time/unit/review.
#      Anything else is an unknown Git lock — do not touch it.
#   3. Read the unit's gate_history in .governance/flow-unit-runtime.json to
#      decide whether the consumption already committed.
#   4. Delete the lock file and keep a record of path and content.
#   5. Not consumed: restore the reviewed candidate and rerun
#      `loop gate --unit <id> --gate <gate> --review <review>` for exactly one
#      consumption. Already consumed: a rerun only replays; missing audit
#      events go through the existing audit recovery.
# ═══════════════════════════════════════════════════════════════════════════

#: Ownership marker magic (C6): a lock created by this guard is recognizable.
INDEX_LOCK_MAGIC = "SPG release-candidate guard index lock v6"
#: Explicit shorter comparison budget (C5), replacing the folded 30 s default.
#: FIX-662 N8: one monotonic deadline for all identity-resolution git calls.
GUARD_COMPARE_TIMEOUT = 10
#: Replacement retry ceiling, same value as loop_paro_engine._replace_with_retry;
#: a test pins the equality so neither side silently drifts (FIX-663 N5).
INDEX_REPLACE_ATTEMPTS = 12
#: The mapped gate status meaning "passed". Mirrors
#: loop_gate_processor._MAPPED_PASSED without importing the gate processor here;
#: a test pins both literals equal (FIX-663 N4 follow-up).
GUARD_MAPPED_PASSED = "passed"

#: The only cause keys a GuardRefusal may carry (FIX-663 N5).
_GUARD_CAUSE_KEYS = ("guard_binding_mismatch", "identity_unknown", "index_busy",
                     "candidate_mismatch", "candidate_failed", "candidate_timeout")


class GuardRefusal(Exception):
    """Refusal of the final protected commit with a machine-readable cause key.

    cause_key is one of _GUARD_CAUSE_KEYS; details may carry lock paths and
    OS errors. Zero writes, zero events — the runtime replacement never starts.
    """

    def __init__(self, cause_key, message, *, details=None):
        if cause_key not in _GUARD_CAUSE_KEYS:
            raise ValueError(f"unknown guard refusal cause key: {cause_key}")
        super().__init__(message)
        self.cause_key = cause_key
        self.details = dict(details or {})


def _guard_norm_path(text):
    """Normalize a Git-provided path for identity comparison (C4).

    ``Path.resolve()`` expands Windows 8.3 short names and case differences to
    the canonical spelling (and resolves symlinks on both platforms) before
    normcase, so every --project-root spelling — short names, case variants,
    forward slashes, trailing slashes — converges on one canonical path.
    """
    return os.path.normcase(os.path.normpath(str(Path(text).resolve())))


def _git_checked(repo_root, *argv, timeout=GUARD_COMPARE_TIMEOUT):
    """One argv-list git invocation with categorized outcome (D6).

    Unlike review_record._git_output this never folds failure reasons into
    None: returns ``(status, returncode, stdout, stderr)`` where status is
    "ok" / "failed" / "timeout" / "unavailable". Zero shell, zero network.
    ``-c core.fsmonitor=false`` keeps the held segment free of FSMonitor
    invocations: even ``diff-index --cached`` consults the fsmonitor hook on
    current Git when the index carries fsmonitor data (V5.5 evidence).
    """
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(repo_root), *argv],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ("timeout", None, "", "")
    except OSError:
        return ("unavailable", None, "", "")
    text = proc.stdout.decode("utf-8", errors="replace")
    return ("ok", proc.returncode, text if "\0" in text else text.strip(),
            proc.stderr.decode("utf-8", errors="replace").strip())


def _guard_identity_call(root, deadline, *argv):
    """One identity-resolution git call inside the shared monotonic budget.

    FIX-662 N8: every call gets ``min(GUARD_COMPARE_TIMEOUT, remaining)`` and a
    spent budget is ``identity_unknown`` — the six probes can no longer stack
    their individual timeouts.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GuardRefusal("identity_unknown",
                           "the guard identity resolution exceeded its shared "
                           f"{GUARD_COMPARE_TIMEOUT} s comparison budget")
    return _git_checked(root, *argv, timeout=min(GUARD_COMPARE_TIMEOUT, remaining))


def _resolve_guard_index(root):
    """Resolve the governance root's own worktree index path, or refuse (C4).

    The candidate is, by definition, the current index of the worktree hosting
    the governance root. The guard refuses anything else fail-closed: a
    GIT_INDEX_FILE redirect, a temporary hook index, a bare repository, a
    missing index file, another worktree's root, or git being unavailable all
    raise GuardRefusal("identity_unknown"). Runs before any lock file is
    created, so a failed identity resolution never leaves a lock behind.
    Returns the index path in Git's own spelling (identity comparisons go
    through _guard_norm_path, so short/case variant roots still converge).

    Known limitation (FIX-663 N10): the governance root must be the top of its
    git worktree. A governance root nested below the worktree top, or one whose
    index cannot be resolved, is refused as ``identity_unknown``; this patch
    does not support such layouts (see references/behavior-protocol.md).
    """
    root = Path(root)
    deadline = time.monotonic() + GUARD_COMPARE_TIMEOUT
    status, _, inside, err = _guard_identity_call(root, deadline, "rev-parse", "--is-inside-work-tree")
    if status != "ok":
        raise GuardRefusal("identity_unknown", f"cannot resolve the git work tree: {status} {err}".strip())
    if inside.strip() != "true":
        raise GuardRefusal("identity_unknown", "the governance root is not inside a git work tree")
    probes = {}
    for key, argv in (("toplevel", ("rev-parse", "--show-toplevel")),
                      ("gitdir", ("rev-parse", "--absolute-git-dir")),
                      ("index", ("rev-parse", "--git-path", "index"))):
        probes[key] = _guard_identity_call(root, deadline, *argv)
        if probes[key][0] != "ok":
            raise GuardRefusal("identity_unknown",
                               f"rev-parse {argv[-1]} failed: {probes[key][3] or probes[key][0]}")
    toplevel = probes["toplevel"][2].strip()
    if _guard_norm_path(toplevel) != _guard_norm_path(root):
        raise GuardRefusal("identity_unknown",
                           f"git toplevel {toplevel!r} differs from the governance root {str(root)!r}")
    index_text = probes["index"][2].strip()
    index_path = Path(index_text) if os.path.isabs(index_text) else Path(toplevel) / index_text
    expected = Path(probes["gitdir"][2].strip()) / "index"
    if _guard_norm_path(index_path) != _guard_norm_path(expected):
        raise GuardRefusal("identity_unknown",
                           f"resolved index {str(index_path)!r} is not this worktree's regular index "
                           f"{str(expected)!r}; a GIT_INDEX_FILE redirect or temporary index is in effect")
    if not index_path.is_file():
        raise GuardRefusal("identity_unknown", f"the worktree index {index_path} does not exist")
    # Adopted N1: a partial clone could make the in-lock diff-index prefetch
    # missing objects; the guard never runs network code under the lock.
    for argv in (("config", "--get", "extensions.partialClone"),
                 ("config", "--get-regexp", r"^remote\..*\.promisor$")):
        status, code, out, _ = _guard_identity_call(root, deadline, *argv)
        if status == "timeout":
            raise GuardRefusal("identity_unknown",
                               "the guard identity resolution timed out inside its shared comparison budget")
        if status == "ok" and code == 0 and out.strip():
            raise GuardRefusal("identity_unknown",
                               "partial clone repositories are not supported by the release candidate guard")
    return index_path


def candidate_matches_index(root, tree, *, timeout=GUARD_COMPARE_TIMEOUT):
    """The shared categorized full-index comparison (C2, C5).

    Same argv as validate_release_recheck_review's final check. Returns one of
    "match" / "mismatch" / "failed" / "timeout" — the four outcomes stay
    distinguishable instead of folding into None.
    """
    status, code, _, _ = _git_checked(
        root, "diff-index", "--cached", "--quiet", "--ignore-submodules=none", tree, "--", timeout=timeout)
    if status == "timeout":
        return "timeout"
    if status != "ok":
        return "failed"
    if code == 0:
        return "match"
    if code == 1:
        return "mismatch"
    return "failed"


def _is_protected(unit, gate, mapped=None):
    """The FIX-656 protected write, defined once (FIX-663 N4).

    Protected means a versioned release recheck's G9 pass: the unit carries the
    ``recheck.release_review_sha256`` marker and the gate is G9. When ``mapped``
    is supplied it must be the mapped "passed" status (the final G9 pass); a
    pending/recheck question passes ``None`` to ask about the unit's marking.
    Callers: ``loop_workflow._pending_release_review``,
    ``loop_workflow._release_candidate_guard`` and
    ``loop_gate_processor``'s enforced guard rule.
    """
    if mapped is not None and mapped != GUARD_MAPPED_PASSED:
        return False
    return gate == "G9" and bool((unit.get("recheck") or {}).get("release_review_sha256"))


class _GuardIndexLock:
    """A guard-owned Git index.lock (C6).

    Single O_CREAT|O_EXCL acquisition — any OSError is a busy refusal. The
    file carries an ownership marker (magic + pid/time/unit/review) so an
    orphan left by a hard kill is attributable. Release order: close handle →
    unlink → bounded retry → report via ``cleanup_error`` (never raise over an
    already-committed state). The guard never deletes a lock it did not
    create: an acquire failure touches nothing.
    """

    def __init__(self, index_path, marker):
        self.index_path = Path(index_path)
        self.marker = marker
        self.fd = None
        self.cleanup_error = None

    @property
    def lock_path(self):
        return self.index_path.with_name(self.index_path.name + ".lock")

    def acquire(self):
        try:
            self.fd = os.open(str(self.lock_path),
                              os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
        except OSError as exc:
            raise GuardRefusal("index_busy",
                               f"the git index is locked at {self.lock_path}; wait for the other writer, "
                               "or follow the authorized cleanup steps, then rerun loop gate with the "
                               "same review registration",
                               details={"lock_path": str(self.lock_path),
                                        "os_error": f"{type(exc).__name__}: {exc}"}) from exc
        try:
            os.write(self.fd, self.marker.encode("utf-8"))
        except OSError as exc:
            # Advisory only — but record it so an orphan stays attributable.
            self.cleanup_error = f"index lock marker write failed: {type(exc).__name__}: {exc}"
        return self

    def close(self):
        import time
        if self.fd is None:
            return
        try:
            os.close(self.fd)
        except OSError as exc:
            self.cleanup_error = f"index lock handle close failed: {type(exc).__name__}: {exc}"
        self.fd = None
        last = None
        for attempt in range(6):
            try:
                os.unlink(str(self.lock_path))
                return
            except FileNotFoundError:
                return
            except OSError as exc:
                last = exc
                time.sleep(0.004 * (2 ** attempt))
        self.cleanup_error = (f"index lock cleanup failed at {self.lock_path}: "
                              f"{type(last).__name__}: {last}; follow the authorized cleanup steps "
                              "documented in loop_alignment (guard module header)")


def release_candidate_guard(root, *, unit_id, gate, iteration, attempt, tree, evidence_ref):
    """Bind the final-pass commit guard to one verified review receipt (C1).

    Every parameter comes from the same in-memory receipt/binding that
    ``loop_workflow._gate_review_locked`` verified — nothing is re-read from
    disk. Returns ``bind(on_disk_unit)``; the PARO engine calls it inside the
    .cas commit critical section, immediately after the replacement bytes are
    frozen and before the atomic replacement:

        1. binding identity: unit, gate, iteration and attempt must match the
           on-disk unit (GuardRefusal "guard_binding_mismatch" otherwise);
        2. index identity resolution (C4) — before any lock file exists;
        3. single O_CREAT|O_EXCL acquisition of ``<index>.lock`` (C6);
        4. one categorized diff-index comparison under the lock (C5).

    On success bind returns the acquired guard session — the index lock — which
    spans the replacement and its read-back. The caller must release it exactly
    once via ``loop_paro_engine._release_guard_session``; that release never
    raises over an already-committed state (C3). Cleanup failures surface via
    the session's ``cleanup_error`` / the release result and must be reported by
    the caller after the committed state is disclosed.
    """
    root = Path(root)
    marker = (f"{INDEX_LOCK_MAGIC}\npid: {os.getpid()}\n"
              f"time: {datetime.now(timezone.utc).isoformat()}\n"
              f"unit: {unit_id}\ngate: {gate}\nattempt: {attempt}\nreview: {evidence_ref}\n")

    def bind(on_disk_unit):
        identity = (on_disk_unit.get("flow_unit_id"),
                    (on_disk_unit.get("gate_state") or {}).get("gate_id"),
                    (on_disk_unit.get("loop_state") or {}).get("loop_count"),
                    len(on_disk_unit.get("gate_history") or []))
        if identity != (unit_id, gate, iteration, attempt):
            raise GuardRefusal("guard_binding_mismatch",
                               f"the verified review binding {unit_id}/{gate}/{iteration}/{attempt} no longer "
                               f"matches the disk unit {identity}; rerun loop gate with the review for the "
                               "current attempt")
        index_path = _resolve_guard_index(root)
        lock = _GuardIndexLock(index_path, marker).acquire()
        try:
            verdict = candidate_matches_index(root, tree)
            if verdict != "match":
                reasons = {
                    "mismatch": "the staged candidate no longer matches the reviewed tree; restore the reviewed "
                                "candidate and rerun loop gate with the same review registration",
                    "timeout": "the candidate comparison timed out; rerun loop gate with the same review "
                               "registration",
                    "failed": "the candidate comparison failed; inspect the worktree and rerun loop gate with "
                              "the same review registration",
                }
                raise GuardRefusal(f"candidate_{verdict}", reasons[verdict],
                                   details={"tree": tree, "index_lock": str(Path(index_path).with_name(
                                       Path(index_path).name + ".lock"))})
            return lock
        except BaseException as exc:
            # FIX-662 N6: any exception between acquisition and return releases
            # the guard-owned lock exactly once. A release failure is recorded
            # (details/add_note) and never masks the original exception.
            from loop_paro_engine import _release_guard_session

            cleanup_errors = _release_guard_session(lock)
            if cleanup_errors:
                message = "release candidate guard index lock cleanup: " + "; ".join(cleanup_errors)
                if isinstance(exc, GuardRefusal):
                    exc.details.setdefault("cleanup_errors", cleanup_errors)
                elif hasattr(exc, "add_note"):
                    exc.add_note(message)
            raise

    return bind


def _versioned_g9_exit(unit, item, binding):
    """Classify an already verified exit without trusting missing runtime metadata."""
    gate = unit["gate_state"]["gate_id"]
    if "G9" not in (gate, item["gate"]):
        return False
    release_fields = ("release_version", "release_reviewer")
    historical = tuple((binding or {}).get(key) for key in release_fields)
    runtime = tuple(unit.get(key) for key in release_fields)
    if historical == runtime == (None, None):
        return False
    version, reviewer = historical
    if (gate != item["gate"] or historical != runtime
            or not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
            or not isinstance(reviewer, str) or not reviewer.strip() or reviewer != item["actor"]):
        raise ValueError("the runtime release binding disagrees with its verified historical G9 review")
    return True


def recheck(root, unit_id):
    from loop_workflow import _payload, _unit, runtime_path
    from loop_revalidation import exit_issue, owner_for
    from checks.loop_receipts import verify_attempt
    import loop_event_log
    import loop_paro_engine

    path = runtime_path(root)
    with loop_event_log._cross_process_lock(path), loop_paro_engine._commit_lock(path):
        state = _payload(path)
        unit = _unit(state, unit_id)
        if unit.get("recheck") and unit["runtime_status"] in ("active", "dormant"):
            return unit
        if unit["runtime_status"] != "completed":
            raise ValueError("recheck requires a completed unit with stale acceptance evidence")
        history = unit["gate_history"]
        attempt = len(history) - 1
        last = history[attempt]
        binding = verify_attempt(root, unit, last, attempt)
        digest = None
        if _versioned_g9_exit(unit, last, binding):
            digest = _release_review_drift(root, unit, last, attempt, binding)
            if not digest:
                raise ValueError("the latest scoped acceptance is still current or the release binding drift cannot be verified")
        elif not exit_issue(root, unit, owner_for(state, unit)):
            raise ValueError("the latest scoped acceptance is still current")
        _reopen(unit, last["evidence_ref"])
        if digest:
            unit["recheck"]["release_review_sha256"] = digest
        loop_paro_engine._atomic_replace_bytes(path, loop_paro_engine._serialize(state))
        return unit


def revise(root, unit_id, evidence, decision=None):
    from loop_workflow import _payload, _unit, runtime_path
    import loop_event_log
    import loop_paro_engine

    path = runtime_path(root)
    source = _project_path(Path(root), evidence)
    if source == path:
        raise ValueError("revision evidence must be separate from the runtime")
    _hash_file(source, nonempty=True)
    raw = source.read_bytes()
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
    keys = {"id", "kind", "unit", "base_revision", "actor", "reason", "criteria"}
    if isinstance(event, dict) and event.get("kind") == "authorization":
        keys.add("response")
    if not _revision_shape(event) or set(event) != keys or event["unit"] != unit_id:
        raise ValueError("revision needs a scoped original statement, source identity, affected criteria and base revision")
    digest = hashlib.sha256(raw).hexdigest()
    if event["kind"] == "counterevidence" and decision:
        raise ValueError("counterevidence does not authorize changes to the goal")
    from ledger_identifiers import control_character_refusal

    refusal = control_character_refusal(
        ("--evidence", evidence), ("revision evidence.json", event), ("--decision", decision))
    if refusal:
        raise refusal
    with loop_event_log._cross_process_lock(path), loop_paro_engine._commit_lock(path):
        state = _payload(path)
        unit = _unit(state, unit_id)
        if "root_contract" not in unit:
            raise ValueError("revise the root that owns the original criteria")
        if event["kind"] == "authorization":
            if not isinstance(event["response"], dict) or event["response"].get("source") == evidence:
                raise ValueError("the original user response must be separate from the revision")
            authorization = _authorization(root, unit, event, digest, decision)
        revisions = unit.setdefault("contract_revisions", [])
        record = dict(event, evidence=evidence, sha256=digest, decision=decision)
        if decision:
            record["authorization"] = authorization
        for prior in revisions:
            if prior["id"] == event["id"]:
                if all(prior.get(k) == v for k, v in record.items()):
                    return prior
                raise ValueError("revision id was already consumed")
        if event["base_revision"] != len(revisions):
            raise ValueError("root revision changed; read the current acceptance before revising")
        if event["kind"] == "counterevidence" and any(
                current_criteria(unit).get(k) != v for k, v in event["criteria"].items()):
            raise ValueError("counterevidence must name existing criteria with their current wording")
        if unit.get("acceptance_command") and event["kind"] == "authorization":
            raise ValueError("changing a fixed command requires a newly authorized unit and acceptance operation")
        record["attempt"] = len(unit.get("gate_history", []))
        by_id = {u["flow_unit_id"]: u for u in state["flow_units"]}
        if unit.get("product_contract_sha256"):
            from loop_revalidation import displaced_evidence
            record["prior_evidence"] = displaced_evidence(root, unit, event["criteria"], by_id)
        revisions.append(record)
        historical = acceptance_successors(state["flow_units"])
        for child in state["flow_units"]:
            affected = child is unit or (root_unit(child, by_id) is unit and (
                child.get("continues_contract") or set(child.get("criterion_scope", [])).intersection(event["criteria"])))
            if child["flow_unit_id"] not in historical and affected:
                _reopen(child, evidence)
        loop_paro_engine._atomic_replace_bytes(path, loop_paro_engine._serialize(state))
        return record
