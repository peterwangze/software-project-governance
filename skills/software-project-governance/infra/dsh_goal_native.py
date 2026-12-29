"""JSON preflight for an opted-in DSH native goal. The host owns all native mutations."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

import delivery_acceptance as acceptance  # noqa: E402
import goal_bridge as bridge  # noqa: E402
from dsh_goal_work import read_work_packages  # noqa: E402
from execution_packet import read_goal_packets as _load_packets  # noqa: E402
from goal_planning import has_active_goal_work, plan_goal_candidates  # noqa: E402
from governance_store import LOCK_DIR_NAME, StoreError, _TargetLock  # noqa: E402


PROFILE = ".governance/dsh-goal.json"
# FIX-733: stay well below the adapter's 20s policy subprocess timeout so active
# contention returns a structured HOLD LOCK_CONTENTION instead of being killed
# while holding the target lock.
LOCK_WAIT_SECONDS = 5.0
MAX_REQUEST = 64 * 1024
_MAX_NUMBER = 2**53 - 1
_REQUEST_FIELDS = {"schema_version", "action", "session_id", "goal_id", "revision", "objective", "max_rounds", "usage"}
_ADAPTER_EDIT_FIELDS = {"old_max_rounds", "new_max_rounds", "rounds_started", "reason"}
_PROFILE_FIELDS = {"intent_sha256", "budget", "contract"}
_LIMIT_FIELDS = {"rounds": "max_rounds", "tokens": "max_tokens", "wall_clock": "max_seconds"}
_TREE_ACTIONS = ("tree-stop", "tree-settle")
_DIRECT_FIELDS = {"workspace", "sessionId", "intentSha256", "criterionId", "workPackageId", "receipt",
                  "receiptSha256", "preflightWorkspace", "preflightSessionId", "recipeSha256",
                  "sourceSha256", "sourceRoot", "reproducer", "reproducerSha256", "profileSha256"}


def _number(value, dimension, *, positive=False):
    if dimension != "wall_clock" and type(value) is not int:
        raise ValueError("expected integer budget measurement or limit")
    bridge._budget_number(value, dimension, positive=positive)
    if value > _MAX_NUMBER:
        raise ValueError("budget measurement or limit is too large")
    return value


def _request(stream):
    raw = stream.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        raise ValueError("request is too large")
    request = json.loads(raw.decode("utf-8"), object_pairs_hook=acceptance._json_object)
    action = request.get("action") if isinstance(request, dict) else None
    tree = action in _TREE_ACTIONS
    fields = _REQUEST_FIELDS | {"tree"} if tree else _REQUEST_FIELDS
    # FIX-690 §3.1 (N-16): the host may map a unit or child session to a
    # review line ``<task>:<gate>``; the field is optional, and a request
    # without it stays a target-level public usage record (the adapter
    # tier of the record refusal).
    if isinstance(request, dict) and "line_key" in request:
        fields = fields | {"line_key"}
    if action == "admit" and "direct_repair" in request:
        fields |= {"direct_repair"}
    if action == "admit" and "adapter_round_limit_edit" in request:
        fields |= {"adapter_round_limit_edit"}
    if (not isinstance(request, dict) or request.keys() != fields
            or type(request["schema_version"]) is not int or request["schema_version"] != 1
            or action not in ("admit", "complete", *_TREE_ACTIONS)
            or not bridge._valid_native_session_id(request["session_id"])
            or not isinstance(request["goal_id"], str)
            or not bridge._GOAL_ID_RE.fullmatch(request["goal_id"])
            or not bridge._valid_native_revision(request["revision"])
            or not isinstance(request["objective"], str) or not request["objective"].strip()
            or ("line_key" in request
                and (not isinstance(request["line_key"], str)
                     or not bridge._LINE_KEY_RE.fullmatch(request["line_key"])))):
        raise ValueError("invalid native goal request")
    acceptance._project_path_parts(request["goal_id"] + ".json")
    request["objective"].encode("utf-8")
    _number(request["max_rounds"], "rounds", positive=True)
    usage = request["usage"]
    if not isinstance(usage, dict) or "rounds" not in usage or usage.keys() - {"rounds", "tokens", "seconds"}:
        raise ValueError("invalid native goal usage")
    for field, value in usage.items():
        _number(value, "wall_clock" if field == "seconds" else field)
    if "adapter_round_limit_edit" in request:
        bridge._validate_adapter_round_limit_edit(
            request["adapter_round_limit_edit"])
    if tree:
        branch = request["tree"]
        if (not isinstance(branch, dict) or branch.keys() != {"id", "observation"}
                or not isinstance(branch["id"], str)
                or len(branch["id"]) != 32 or any(c not in "0123456789abcdef" for c in branch["id"])
                or usage.keys() != {"rounds", "tokens", "seconds"}):
            raise ValueError("invalid DSH goal tree request")
        bridge._validate_tree_observation(branch["observation"])
    return request


def _reply(request, status, code, **details):
    result = {"schema_version": 1, "status": status, "code": code}
    if request is not None:
        result.update({key: request[key] for key in ("session_id", "goal_id", "revision")})
    return {**result, **details}


def _optional_path(path: Path, *, directory=False):
    try:
        info = acceptance._plain_stat(path)
    except FileNotFoundError:
        return False
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("expected governance directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected a regular governance record with one link")
    return True


def _profile(root, request):
    path = root / PROFILE
    record, _ = acceptance._read_record(path, _PROFILE_FIELDS, max_bytes=MAX_REQUEST)
    if (not isinstance(record["intent_sha256"], str)
            or not acceptance._SHA256.fullmatch(record["intent_sha256"])):
        raise ValueError("invalid profile intent hash")
    draft = record["contract"]
    budget = record["budget"]
    if (not isinstance(draft, dict) or draft.keys() != acceptance.CONTRACT_FIELDS - {"goal_id"}
            or not isinstance(budget, dict) or budget.keys() != set(_LIMIT_FIELDS.values())):
        raise ValueError("invalid profile contract or budget")
    contract = {**draft, "goal_id": request["goal_id"], "schema_version": 1}
    acceptance._validate_contract(contract)
    parts = acceptance._project_path_parts(contract["artifact"])
    if parts == [".governance"] or contract["artifact"] in (acceptance.CONTRACT, acceptance.RECEIPT):
        raise ValueError("artifact must be separate from the acceptance records")
    config = {
        name: {"limit": _number(budget[field], name, positive=True),
               "warn_ratio": bridge.DEFAULT_BUDGET_CONFIG["rounds"]["warn_ratio"],
               "danger_ratio": 1.0, "source": "user"}
        for name, field in _LIMIT_FIELDS.items()
    }
    packages, work_hash = read_work_packages(root, record["intent_sha256"], contract["criteria"])
    frozen = {**record, "work_sha256": work_hash} if work_hash is not None else record
    profile_hash = hashlib.sha256(_encode(frozen)).hexdigest()
    return record["intent_sha256"], profile_hash, contract, config, packages


def _encode(record):
    return (json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _absolute_record_path(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("expected a canonical absolute native repair path")
    return path


def _source_sha256(root, relative):
    source = acceptance._project_path(root, relative)
    if not _optional_path(source, directory=True):
        raise ValueError("missing native repair source root")
    rows, pending, entries, size = {}, [source], 0, 0
    while pending:
        for item in pending.pop().iterdir():
            if item.parent == source and item.name in {"node_modules", "dist"}:
                continue
            entries += 1
            info = acceptance._plain_stat(item)
            size += info.st_size if stat.S_ISREG(info.st_mode) else 0
            if entries > 4096 or size > 128 * 1024 * 1024:
                raise ValueError("native repair source exceeds attestation bounds")
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                rows[item.relative_to(source).as_posix()] = acceptance._hash_file(item)
            else:
                raise ValueError("native repair source is not a plain tree")
    if not rows:
        raise ValueError("native repair source is empty")
    payload = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _direct_repair(root, request, packages, scope, contract_sha256, profile_sha256):
    hint = request.get("direct_repair")
    if not isinstance(hint, dict) or hint.keys() not in (_DIRECT_FIELDS, _DIRECT_FIELDS | {"contractSha256"}):
        raise ValueError("invalid native repair entry")
    if any(not isinstance(value, str) or not value or len(value) > 4096 for value in hint.values()):
        raise ValueError("invalid native repair field")
    for field in ("intentSha256", "recipeSha256", "receiptSha256", "sourceSha256", "reproducerSha256"):
        if not acceptance._SHA256.fullmatch(hint[field]):
            raise ValueError("invalid native repair fingerprint")
    if (_absolute_record_path(hint["workspace"]) != root or hint["sessionId"] != request["session_id"]
            or hint["profileSha256"] != profile_sha256
            or hint["intentSha256"] != hashlib.sha256(request["objective"].encode("utf-8")).hexdigest()):
        raise ValueError("native repair scope mismatch")
    claim = hint.get("contractSha256")
    if scope and claim is None:
        return None  # A process restart or later opt-in cannot grant a first-admission exception.
    if (scope and claim != contract_sha256) or (scope is None and claim is not None):
        raise ValueError("native repair claim does not match admission")
    criterion, package = hint["criterionId"], hint["workPackageId"]
    if not any(item["id"] == package and item["criteria"] == [criterion]
               and (item["action"], item["method"]) == ("repair", "repair-criterion") for item in packages):
        raise ValueError("native repair must select one typed repair work package for one criterion")
    receipt_path = _absolute_record_path(hint["receipt"])
    canary = _absolute_record_path(hint["preflightWorkspace"])
    if (root.is_relative_to(canary) or canary.is_relative_to(root)
            or receipt_path.is_relative_to(root) or receipt_path.is_relative_to(canary)
            or not bridge._valid_native_session_id(hint["preflightSessionId"])
            or hint["preflightSessionId"] == request["session_id"]):
        raise ValueError("native repair receipt is not independently hosted")
    receipt, digest = acceptance._read_record(receipt_path, {
        "session_id", "workspace", "recipe_sha256", "status", "browser", "build",
    }, max_bytes=MAX_REQUEST)
    if (digest != hint["receiptSha256"] or receipt["session_id"] != hint["preflightSessionId"]
            or _absolute_record_path(receipt["workspace"]) != canary
            or receipt["recipe_sha256"] != hint["recipeSha256"] or receipt["status"] != "PASS"):
        raise ValueError("native repair receipt does not match the preflight identity")
    browser, build = receipt["browser"], receipt["build"]
    if (not isinstance(browser, dict) or not isinstance(build, dict)
            or (browser.get("status"), browser.get("code"), browser.get("journey")) != ("PASS", "BROWSER_EXECUTED", "FAIL")
            or type(browser.get("exit_code")) is not int or browser["exit_code"] != 1
            or (build.get("status"), build.get("code")) != ("PASS", "BUILD_EXECUTED")
            or type(build.get("exit_code")) is not int or build["exit_code"] != 0
            or browser.get("mode") != "workspace-write" or build.get("mode") != "workspace-write"
            or browser.get("enforcement") not in ("partial", "full")
            or build.get("enforcement") != browser["enforcement"]
            or not isinstance(build.get("artifact_sha256"), str)
            or not acceptance._SHA256.fullmatch(build["artifact_sha256"])):
        raise ValueError("native repair requires an executed browser failure and a fresh build")
    if scope is None:
        for workspace in {root, canary}:
            proof = acceptance._project_path(workspace, hint["reproducer"])
            if (acceptance._hash_file(proof, nonempty=True) != hint["reproducerSha256"]
                    or _source_sha256(workspace, hint["sourceRoot"]) != hint["sourceSha256"]):
                raise ValueError("native repair input differs from the frozen preflight")
    work = {"criterion_id": criterion, "work_package_id": package, "preflight_receipt_sha256": digest}
    bridge._validate_direct_work(work)
    return work


def _publish_contract(path, contract):
    """Publish the full bytes atomically and never replace an existing record."""
    descriptor, scratch = tempfile.mkstemp(prefix="delivery-contract.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_encode(contract))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            if os.name == "nt":
                os.rename(scratch, path)
            else:
                os.link(scratch, path)
        except FileExistsError:
            pass  # The caller verifies the winner before binding.
    finally:
        Path(scratch).unlink(missing_ok=True)




def _snapshot(artifact):
    used = bridge._bound_usage(artifact)
    effective = bridge._effective_budget_config(artifact)
    zones = bridge._judge_bound_usage(used, effective)["zones"]
    path_state = bridge._as_path_state(artifact)
    snapshot = {
        "contract_sha256": artifact["contract_sha256"], "goal_state": artifact["state"],
        "checkpoint_materialized": artifact["checkpoint_materialized"],
        "open_obligations": len(artifact["obligations"]),
        "budget": {"zones": zones, "unmeasured_dimensions": sorted(artifact["budget_config"].keys() - used.keys())},
        "artifact_revision": bridge._goal_revision_value(artifact),
        "current_path_id": path_state.get("current_path_id"),
        "path_state": bridge._progress_summary(artifact),
        "path_budget": bridge._path_budget_summary(artifact),
        "disclosures": bridge._source_disclosures(artifact),
        **({"tree_stop": artifact["tree_stop"]} if "tree_stop" in artifact else {}),
    }
    if path_state.get("switch_pending") or path_state.get("parked") or artifact["state"] in ("DRAINING", "CHECKPOINTED"):
        snapshot["switch_menu"] = list(bridge.SWITCH_MENU)
    if artifact["state"] in ("DRAINING", "CHECKPOINTED"):
        snapshot["legacy_recovery_token"] = bridge._legacy_recovery_token(artifact)
    return snapshot


def _short_plan(project_root, goal, packages, direct_repair=None, goal_status=None,
                acceptance=None):
    governance_dir = project_root / ".governance"
    try:
        result = plan_goal_candidates(project_root, goal, load_packets=lambda: _load_packets(governance_dir),
                                      work_packages=packages, direct_repair=direct_repair,
                                      _validated_goal_status=goal_status,
                                      _validated_acceptance=acceptance)
    except (OSError, ValueError, RecursionError, StoreError):
        return {"state": "ERROR"}
    return {
        "state": result["state"],
        "criterion_gaps": {key: value for key, value in list(result.get("criterion_gaps", {}).items())[:32]
                           if len(key) <= 128},
        "recommendations": [
            {"task_id": item["task_id"], "action": item["action"], "mode": item["mode"],
             "estimated_rounds": item["estimated_rounds"]}
            for item in result["recommended_top_n"] if len(item["task_id"]) <= 128
        ],
        "in_flight_count": len(result["in_flight"]),
        "work_packages": result.get("work_packages", [])[:3],
        **({"direct_repair": True} if result.get("direct_repair") else {}),
    }


def _tree_report(request, target, artifact, governance_dir):
    branch = request["tree"]
    stop = artifact.get("tree_stop")
    same_stop = stop is not None and stop["id"] == branch["id"] and stop["revision"] == request["revision"]
    state = artifact["state"]
    settling = request["action"] == "tree-settle"
    if settling:
        if (not same_stop
                or state not in ("RUNNING", "DRAINING", "CHECKPOINTED", "PARKED", "BLOCKED")):
            return _reply(request, "HOLD", "TREE_STOP_MISMATCH")
        if stop["status"] != "PENDING":
            return _reply(request, "HOLD", "TREE_TAIL_RECORDED", **_snapshot(artifact))
    elif state != "RUNNING" or (stop is not None and stop["revision"] >= request["revision"]):
        code = "TREE_BUDGET_STOPPED" if same_stop else "TREE_STOP_MISMATCH"
        return _reply(request, "HOLD", code, **_snapshot(artifact))

    config = artifact["budget_config"]
    used = bridge._bound_usage(artifact)
    usage = request["usage"]
    measured = {"rounds": usage["rounds"], "tokens": usage["tokens"], "wall_clock": usage["seconds"]}
    effective = bridge._effective_budget_config(artifact)
    zones = bridge._judge_bound_usage({key: max(used.get(key, 0), value)
                                      for key, value in measured.items()}, effective)["zones"]
    artifact["budget_consumption"] = zones
    artifact.setdefault("usage_source", {}).update(
        {key: "host" for key, value in measured.items() if value is not None})
    if settling:
        observation = dict(branch["observation"])
        observation["sessions"] = max(observation["sessions"], stop["observation"]["sessions"])
        if branch["observation"]["sessions"] < stop["observation"]["sessions"]:
            observation["missing_sessions"] += stop["observation"]["sessions"] - branch["observation"]["sessions"]
        if any(measured[key] < used.get(key, 0) for key in ("tokens", "wall_clock")):
            observation["flush_failures"] += 1
        stop["observation"] = observation
        stop["status"] = ("INCOMPLETE" if any(observation[key] for key in bridge._TREE_COUNTS - {"sessions"})
                          else "SETTLED")
        bridge._save(target, artifact)
        return _reply(request, "HOLD", "TREE_TAIL_RECORDED", **_snapshot(artifact))

    path_state = bridge._as_path_state(artifact)
    path_budget = bridge._path_budget_summary(artifact)
    dimensions = [
        key for key in ("tokens", "wall_clock")
        if key in path_budget and measured[key] >= path_budget[key]["line"]
    ]
    if not dimensions:
        return _reply(request, "HOLD", "TREE_BUDGET_NOT_REACHED", **_snapshot(artifact))
    current = bridge._current_path(path_state)
    for dimension in dimensions:
        current["budget_triggered"][dimension] = True
    progress = bridge._progress_snapshot(artifact, request["goal_id"], governance_dir)
    if path_state.get("path_has_accepted") or progress["accepted_new"]:
        bridge._save(target, artifact)
        return _reply(request, "ALLOW", "TREE_BUDGET_REMINDER",
                      reminder="path budget line reached with an accepted result — "
                               "remind and continue; no pause, no checkpoint",
                      **_snapshot(artifact))
    if not progress["visible"]:
        bridge._save(target, artifact)
        snapshot = _snapshot(artifact)
        snapshot["disclosures"] = list(snapshot.get("disclosures", [])) + [
            "PROGRESS_UNAVAILABLE_REMINDER_ONLY"]
        return _reply(request, "ALLOW", "TREE_BUDGET_REMINDER",
                      reminder="path budget line reached but progress is not visible — "
                               "remind and continue; no path switch, no tree stop",
                      **snapshot)
    trigger = bridge._path_trigger(
        artifact, "budget_line_no_result:" + ",".join(sorted(dimensions)), dimensions,
        progress=progress)
    artifact["tree_stop"] = {
        "id": branch["id"], "revision": request["revision"], "status": "PENDING",
        "dimensions": dimensions, "observation": branch["observation"],
    }
    bridge._save(target, artifact)
    if trigger["result"] == "parked":
        return _reply(request, "HOLD", "GOAL_PARKED",
                      handoff=trigger.get("handoff"),
                      trigger_id=trigger.get("trigger_id"), **_snapshot(artifact))
    return _reply(request, "HOLD", "PATH_SWITCH_REQUIRED",
                  trigger_id=trigger.get("trigger_id"), **_snapshot(artifact))


def _run_locked(root, target, request):
    goal = request["goal_id"]
    governance_dir = root / ".governance"
    action = request["action"]
    existing = _optional_path(target)
    artifact, error = bridge._load_artifact(target, goal, bridge.DEFAULT_BUDGET_CONFIG)
    if error:
        return _reply(request, "HOLD", "STATE_INVALID")
    # M10-03/DEC-665: every request payload value this native operation can
    # consume later is validated here, before any business save.  The
    # artifact's consumed fields (including each path's round-limit edit
    # history) are already covered by _load_artifact's complete schema gate.
    if "adapter_round_limit_edit" in request:
        try:
            bridge._validate_adapter_round_limit_edit(
                request["adapter_round_limit_edit"])
        except (TypeError, ValueError):
            return _reply(request, "HOLD", "STATE_INVALID")
    scope = artifact.get("native_dsh")
    if not _optional_path(root / PROFILE):
        return (_reply(request, "HOLD", "CONFIG_MISSING") if scope
                else _reply(request, "NOT_CONFIGURED", "NO_PROFILE"))
    if bridge.bridge_disabled():
        return _reply(request, "HOLD", "BRIDGE_DISABLED")
    intent_hash, profile_hash, contract, config, packages = _profile(root, request)
    intent = request["objective"]
    if hashlib.sha256(intent.encode("utf-8")).hexdigest() != intent_hash:
        return _reply(request, "HOLD", "INTENT_MISMATCH")
    if scope is not None:
        if (scope["session_id"] != request["session_id"] or artifact["original_intent"] != intent):
            return _reply(request, "HOLD", "SCOPE_MISMATCH")
        if request["revision"] < scope["revision"] and action != "tree-settle":
            return _reply(request, "HOLD", "STALE_REVISION")
        if profile_hash != scope["profile_sha256"]:
            return _reply(request, "HOLD", "PROFILE_CHANGED")
        config = artifact["budget_config"]
    elif existing or action != "admit":
        return _reply(request, "HOLD", "NATIVE_BINDING_REQUIRED")
    # FIX-688: `rounds` is a consumption disclosure, not a budget line;
    # the host's own max-round enforcement is a known limitation (README).

    direct_repair = None
    direct_error = False
    if "direct_repair" in request:
        try:
            direct_repair = _direct_repair(root, request, packages, scope, artifact.get("contract_sha256"),
                                           profile_hash)
        except (OSError, ValueError, TypeError, RecursionError):
            direct_error = True  # An invalid optional hint cannot change ordinary native admission.

    contract_path = root / acceptance.CONTRACT
    if scope is None and not _optional_path(contract_path):
        _publish_contract(contract_path, contract)
    try:
        current_contract, digest = acceptance._contract(contract_path, max_bytes=MAX_REQUEST * 2)
    except (OSError, ValueError, RecursionError):
        return _reply(request, "HOLD", "CONTRACT_INVALID")
    if current_contract != contract or (scope is not None and digest != artifact["contract_sha256"]):
        return _reply(request, "HOLD", "CONTRACT_CHANGED")

    if action in _TREE_ACTIONS:
        if action == "tree-stop" and request["revision"] != scope["revision"]:
            return _reply(request, "HOLD", "STALE_REVISION")
        return _tree_report(request, target, artifact, governance_dir)

    stop = artifact.get("tree_stop")
    awaiting_native_resume = stop is not None and "resumed_revision" not in stop
    if awaiting_native_resume and (action != "admit" or request["revision"] <= stop["revision"]):
        return _reply(request, "HOLD", "NATIVE_RESUME_REQUIRED", **_snapshot(artifact))
    if awaiting_native_resume and stop["status"] == "PENDING":
        return _reply(request, "HOLD", "TREE_SETTLE_REQUIRED", **_snapshot(artifact))

    if scope is None:
        artifact["budget_config"] = config
        artifact.update(bridge._intent_fields(intent, digest), checkpoint_materialized=False)
    artifact["native_dsh"] = {"session_id": request["session_id"], "revision": request["revision"],
                              "profile_sha256": profile_hash}
    if artifact["state"] != "RUNNING":
        if scope != artifact["native_dsh"]:
            bridge._save(target, artifact)
        snapshot = _snapshot(artifact)
        if artifact["state"] == "PARKED":
            return _reply(request, "HOLD", "GOAL_PARKED",
                          handoff=(snapshot.get("path_state") or {}).get("handoff"),
                          **snapshot)
        if artifact["state"] in ("DRAINING", "CHECKPOINTED"):
            return _reply(request, "HOLD", "PATH_SWITCH_REQUIRED", **snapshot)
        return _reply(request, "HOLD", "AUTHORIZED_RESUME_REQUIRED", **snapshot)

    if direct_repair is not None:
        # Persist the observed association, leaving each admission to validate its live claim.
        artifact["direct_work"] = direct_repair
    progress = bridge._progress_snapshot(artifact, goal, governance_dir)
    record = bridge._record_execution_locked(goal, target, in_flight=False, task_ref="", cost=None,
                                             governance_dir=governance_dir, config=config, artifact=artifact,
                                             usage_source="host", progress=progress,
                                             include_acceptance=True,
                                             line_key=request.get("line_key"),
                                             rounds=request["usage"]["rounds"], tokens=request["usage"].get("tokens"),
                                             seconds=request["usage"].get("seconds"))
    if record.get("error"):
        refreshed, load_error = bridge._load_artifact(target, goal, bridge.DEFAULT_BUDGET_CONFIG)
        snapshot = _snapshot(refreshed if load_error is None else artifact)
        if record.get("code") == bridge.CODE_PATH_SWITCH_REQUIRED:
            return _reply(request, "HOLD", "PATH_SWITCH_REQUIRED", **snapshot)
        if record.get("code") == bridge.CODE_GOAL_PARKED:
            return _reply(request, "HOLD", "GOAL_PARKED",
                          handoff=(snapshot.get("path_state") or {}).get("handoff"),
                          **snapshot)
        return _reply(request, "HOLD", "BUDGET_RECORD_INVALID",
                      detail=record.get("detail"), **snapshot)
    review = record.get("path_review") or {}
    if review.get("result") == "switch_required":
        return _reply(request, "HOLD", "PATH_SWITCH_REQUIRED", **_snapshot(artifact))
    if review.get("result") == "parked":
        snapshot = _snapshot(artifact)
        return _reply(request, "HOLD", "GOAL_PARKED",
                      handoff=(snapshot.get("path_state") or {}).get("handoff"),
                      **snapshot)

    state = _snapshot(artifact)
    if "adapter_round_limit_edit" in request:
        bridge.record_advance_round_limit_edit(
            artifact, request["adapter_round_limit_edit"])
        bridge._save(target, artifact)
        state = _snapshot(artifact)
        state["round_limit_extension_recorded"] = True
    if action == "admit":
        live_work = artifact["direct_work"] if direct_repair is not None else None
        goal_status = bridge._status_from_artifact(artifact) if live_work is not None else None
        plan = _short_plan(root, goal, packages, direct_repair=live_work,
                           goal_status=goal_status,
                           acceptance=record.get("_acceptance"))
        if plan["state"] in ("AWAIT_CONTRACT", "CONTRACT_CHANGED", "HOLD"):
            return _reply(request, "HOLD", "PLAN_GATE_CHANGED", **state, plan=plan)
        unit = bridge.bind_delivery_unit(governance_dir, goal, intent, current_contract, digest)
        state["unit_id"] = unit["flow_unit_id"]
        if awaiting_native_resume:
            stop["resumed_revision"] = request["revision"]
            bridge._save(target, artifact)
        attested = {"direct_repair_attested": True} if direct_repair else {}
        if direct_error:
            attested["direct_repair_code"] = "DIRECT_REPAIR_EVIDENCE_INVALID"
        return _reply(request, "ALLOW", "ADMITTED", **state, plan=plan, **attested)
    verdict = bridge._check_completion(goal, governance_dir)
    if verdict.get("receipt_verdict") not in {"FAIL", "PASS"}:
        return _reply(request, "HOLD", "DELIVERY_ACCEPTANCE_FAILED", **state,
                      acceptance_state=verdict["state"])
    if artifact["obligations"]:
        return _reply(request, "HOLD", "OPEN_OBLIGATIONS", **state, acceptance_state=verdict["state"])
    if has_active_goal_work(governance_dir, goal, artifact["task_ref"], request["session_id"]):
        return _reply(request, "HOLD", "ACTIVE_GOAL_WORK", **state, acceptance_state=verdict["state"])
    import loop_workflow

    outcome = loop_workflow.accept_delivery(root, goal)
    if outcome["decision"] != "exit":
        return _reply(request, "HOLD", "DELIVERY_ACCEPTANCE_FAILED", **state, unit_id=goal,
                      acceptance_state="FAIL", loop_decision=outcome["decision"])
    return _reply(request, "ALLOW", "DELIVERY_ACCEPTED", **state, unit_id=goal, acceptance_state="PASS")


def run(root, request):
    try:
        gov = root / ".governance"
        if not _optional_path(gov, directory=True):
            return _reply(request, "NOT_CONFIGURED", "NO_PROFILE")
        target = bridge._artifact_path(gov, request["goal_id"])
        if _optional_path(target.parent, directory=True):
            locks = target.parent / LOCK_DIR_NAME
            if _optional_path(locks, directory=True):
                _optional_path(locks / (target.name + ".lock"))
        profile_exists = _optional_path(root / PROFILE)
        state_exists = _optional_path(target)
        if not profile_exists:
            if state_exists:
                artifact, error = bridge._load_artifact(target, request["goal_id"], bridge.DEFAULT_BUDGET_CONFIG)
                if error:
                    return _reply(request, "HOLD", "STATE_INVALID")
                if "native_dsh" in artifact:
                    return _reply(request, "HOLD", "CONFIG_MISSING")
            return _reply(request, "NOT_CONFIGURED", "NO_PROFILE")
        if not state_exists and request["action"] != "admit":
            return _reply(request, "HOLD", "NATIVE_BINDING_REQUIRED")
        with _TargetLock(target, timeout_seconds=LOCK_WAIT_SECONDS):
            return _run_locked(root, target, request)
    except StoreError as exc:
        code = "LOCK_CONTENTION" if exc.payload.get("code") == "lock_contention" else "GOVERNANCE_RECORD_INVALID"
        return _reply(request, "HOLD", code)
    except (OSError, ValueError, RecursionError, OverflowError):
        return _reply(request, "HOLD", "GOVERNANCE_RECORD_INVALID")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if not args.project_root.is_absolute():
            raise ValueError("project root must be absolute")
        root = args.project_root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("project root must be a directory")
        request = _request(sys.stdin.buffer)
    except (OSError, ValueError, RecursionError, OverflowError):
        print(json.dumps(_reply(None, "HOLD", "INVALID_REQUEST")))
        return 2
    verdict = run(root, request)
    print(json.dumps(verdict, allow_nan=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
