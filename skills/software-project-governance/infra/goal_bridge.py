"""FEAT-097 / FIX-688 — goal 与预算桥接 (goal↔budget bridge).

RPG session 实测 (报告 §3.1/§3.8): goal 60 轮 6h 撞线 blocked 后静默
续跑 21 轮、38h 仅 2 次 ask — the intent break (意图断层) between the
harness goal mechanism and the governance budget.  This module BRIDGES
the two (it never replaces the harness goal — non_goal):

  ① 状态映射 — ``RUNNING → DRAINING → CHECKPOINTED → BLOCKED`` 及
     FIX-688 的 ``PARKED`` 目标停放，作为 DATA 表
     (:data:`STATE_TRANSITIONS`, grep-able via
     :func:`render_mapping_text`); the harness goal state is an INPUT,
     the governance state is the bridge's own projection;
  ② 路径预算与路径复核 — token/墙钟预算线按路径起点用量加配置额度
     计算；到线只提醒，有被接受成果继续，无成果或连续工作轮无成果
     立即换路径（``path-switch``），连续空路径/本段换法类型用尽则
     目标停放（``PARKED``）并写交接，不停会话；
  ③ checkpoint 工件 — ``.governance/goal-bridge/<goal_id>.json``
     carrying 账本 + 义务 + 修订 + 规则版本 + 预算消耗 + 路径记录;
     cross-session recovery is idempotent; a resume under a DIFFERENT
     rules version is LOUD;
  ④ blocked 后禁未授权续跑；预算/停滞不再产生提问契约，也不再把
     CHECKPOINTED 当作用户裁决点；只有用户能裁决的事项才由协调者问。

Boundaries (non_goals): no harness-goal replacement (mapping only), no
mid-session hot upgrade (rules changes take effect via checkpoint + a
NEW session), no FEAT-095 six-boundary enforcement face.

Rollback (execution-packet rollback_plan): ``GOVERNANCE_GOAL_BRIDGE=off``
disables the bridge gate — ``record_execution`` degrades to a
pass-through (legacy harness-goal behavior, zero state writes).

Composition root: the engine (verify_workflow.py) wires dispatch only
(RISK-039 thin-entry discipline); this module keeps its own parser +
``main``.  stdlib-only at import time (authority_ledger is imported
function-locally for the checkpoint's ledger face — the authority_ledger
peer-leaf pattern).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path

__all__ = [
    "CODE_BLOCKED",
    "CODE_DRAINING",
    "CODE_GOAL_PARKED",
    "CODE_ILLEGAL_TRANSITION",
    "CODE_PATH_SWITCH_REQUIRED",
    "CODE_SCOPE_RULING_REQUIRED",
    "CODE_SCHEMA_VIOLATION",
    "CODE_TREE_TAIL_PENDING",
    "CODE_UNAUTHORIZED_RESUME",
    "DEFAULT_BUDGET_CONFIG",
    "DISABLE_ENV_VAR",
    "PATH_PARK_AFTER_EMPTY_PATHS",
    "PATH_STAGNATION_ROUNDS",
    "STATES",
    "STATE_TRANSITIONS",
    "SWITCH_MENU",
    "add_goal_bridge_arguments",
    "bind_intent",
    "build_parser",
    "cmd_goal_bridge",
    "goal_status",
    "judge_budget",
    "main",
    "record_advance_round_limit_edit",
    "record_execution",
    "record_handoff_note",
    "record_path_switch",
    "record_ruling",
    "render_mapping_text",
    "render_status_text",
    "render_switch_menu_text",
    "render_thresholds_text",
    "write_checkpoint",
]

# ── constants ────────────────────────────────────────────────────────────────

GOVERNANCE_DIR_NAME = ".governance"
STATE_DIR_NAME = "goal-bridge"

#: Rollback switch (execution-packet rollback_plan): any of these values
#: disables the bridge gate (pass-through, zero state writes).
DISABLE_ENV_VAR = "GOVERNANCE_GOAL_BRIDGE"
_DISABLE_VALUES = {"off", "disabled", "0", "false", "no"}

#: The governed goal states (① 状态映射 vocabulary — closed set).
STATES = ("RUNNING", "DRAINING", "CHECKPOINTED", "PARKED", "BLOCKED")

#: The state-transition table — DATA, not code forks (assumption_record:
#: 映射与阈值=配置面数据，调整不动状态机).  Old edges stay for legacy
#: records; new rules never enter DRAINING/CHECKPOINTED automatically.
STATE_TRANSITIONS = {
    ("RUNNING", "danger_zone"): "DRAINING",
    ("RUNNING", "block_decision"): "BLOCKED",
    ("RUNNING", "path_switch"): "RUNNING",
    ("RUNNING", "authorized_resume"): "RUNNING",
    ("RUNNING", "switch_cancelled_by_progress"): "RUNNING",
    ("RUNNING", "park"): "PARKED",
    ("DRAINING", "drained"): "CHECKPOINTED",
    ("DRAINING", "danger_zone"): "CHECKPOINTED",
    ("DRAINING", "path_switch"): "RUNNING",
    ("DRAINING", "block_decision"): "BLOCKED",
    ("CHECKPOINTED", "scope_ruling"): "RUNNING",
    ("CHECKPOINTED", "path_switch"): "RUNNING",
    ("CHECKPOINTED", "block_decision"): "BLOCKED",
    ("PARKED", "path_switch"): "RUNNING",
    ("PARKED", "progress_resume"): "RUNNING",
    ("PARKED", "authorized_resume"): "RUNNING",
    ("PARKED", "block_decision"): "BLOCKED",
    ("BLOCKED", "authorized_resume"): "RUNNING",
}

#: ② 多维权预算危险区阈值 — 首轮保守值 (assumption_record: 轮次 70% /
#: token 70% / 墙钟与成本按基线倍数 1.5×).  Config DATA: callers may
#: pass a custom table; the state machine never branches on which
#: dimension fired.
DEFAULT_BUDGET_CONFIG = {
    "rounds": {"limit": 60, "warn_ratio": 0.60, "danger_ratio": 0.70},
    "tokens": {"limit": 2_000_000, "warn_ratio": 0.60,
               "danger_ratio": 0.70},
    "wall_clock": {"limit": 21_600, "warn_ratio": 1.00,
                   "danger_ratio": 1.50},   # 6h baseline × 1.5
    "cost": {"limit": 100, "warn_ratio": 1.00, "danger_ratio": 1.50},
}

#: Path-review thresholds (本任务估算; config data, thresholds --text).
PATH_STAGNATION_ROUNDS = 3
PATH_PARK_AFTER_EMPTY_PATHS = 3

#: 换思路菜单（闭集、配置面数据）.
SWITCH_MENU = (
    {"id": "narrow-step", "description": "拆小或收窄当前步骤"},
    {"id": "probe-prototype", "description": "先做探针原型减少未知"},
    {"id": "research-precedent", "description": "调研业界做法与先例"},
    {"id": "swap-actor-or-tool", "description": "换工具、换角色或换执行者"},
    {"id": "replan-from-goal", "description": "回到用户目标重新规划"},
)
_SWITCH_IDS = tuple(item["id"] for item in SWITCH_MENU)

#: Dimension CLI spellings (``--rounds`` feeds ``rounds`` etc.).
DIMENSION_FIELDS = {
    "rounds": ("rounds", int),
    "tokens": ("tokens", int),
    "wall_clock": ("seconds", float),
    "cost": ("cost", float),
}
_BUDGET_LINE_DIMENSIONS = ("tokens", "wall_clock")

#: ④ 续跑授权与范围裁决词表 (closed sets).
RULING_DECISIONS = ("reduce-scope", "extend-budget", "continue", "abort")
AUTHORIZED_DECISIONS = ("reduce-scope", "extend-budget", "continue")
_HANDOFF_CATEGORIES = ("要什么", "不可反悔", "担风险", "授权")

#: v0.103.3 rollback-only presentation data (P2-3).  The new rules no
#: longer expose an ask contract; the legacy checkpoint face still does.
_LEGACY_SCOPE_RULING_OPTIONS = (
    {"id": "reduce-scope",
     "description": "缩小目标范围：把不可行的野心裁剪为可行子集，"
                    "剩余部分拆票后续执行"},
    {"id": "extend-budget",
     "description": "扩预算续跑：提高轮次/token/墙钟/成本上限，"
                    "需明示新预算与理由"},
    {"id": "continue",
     "description": "按现预算继续（已确认风险：可能再次收口）"},
    {"id": "abort",
     "description": "终止目标：进入 BLOCKED，未授权不再续跑"},
)
_LEGACY_ASK_CONTRACT = {
    "must_ask": True,
    "channel": "AskUserQuestion",
    "rule": "预算入危险区即收口为 CHECKPOINTED 并 MUST 带范围裁决回用户"
            "（禁静默续跑——意图断层修复，FEAT-097）",
}

#: Closed error-code vocabulary with disposition classes (plain-dict
#: mirror of the contracts closed-enum discipline — same caliber as
#: execution_isolation).
CODE_SCHEMA_VIOLATION = "schema_violation"
CODE_DRAINING = "draining_new_work_refused"
CODE_SCOPE_RULING_REQUIRED = "scope_ruling_required"
CODE_BLOCKED = "blocked_unauthorized"
CODE_UNAUTHORIZED_RESUME = "unauthorized_resume"
CODE_ILLEGAL_TRANSITION = "illegal_transition"
CODE_LOCK_CONTENTION = "lock_contention"
CODE_PATH_SWITCH_REQUIRED = "path_switch_required"
CODE_GOAL_PARKED = "goal_parked"
CODE_TREE_TAIL_PENDING = "tree_tail_pending"
ERROR_DISPOSITIONS = {
    CODE_SCHEMA_VIOLATION: "validation",
    CODE_DRAINING: "conflict",
    CODE_SCOPE_RULING_REQUIRED: "conflict",
    CODE_BLOCKED: "conflict",
    CODE_UNAUTHORIZED_RESUME: "conflict",
    CODE_ILLEGAL_TRANSITION: "validation",
    CODE_LOCK_CONTENTION: "retryable",
    CODE_PATH_SWITCH_REQUIRED: "conflict",
    CODE_GOAL_PARKED: "conflict",
    CODE_TREE_TAIL_PENDING: "retryable",
}

_GOAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PATH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_INTENT_FIELDS = ("original_intent", "intent_sha256", "contract_sha256")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")

_MAX_HISTORY = 100
_MAX_UNAUTHORIZED = 200
_MAX_REFUSALS = 100

ARTIFACT_SCHEMA_VERSION = 1


# ── small helpers ───────────────────────────────────────────────────────────


def bridge_disabled() -> bool:
    """True when the bridge gate is switched off (rollback face)."""
    for name in (DISABLE_ENV_VAR, DISABLE_ENV_VAR + "_DISABLED"):
        raw = (os.environ.get(name) or "").strip().lower()
        if raw in _DISABLE_VALUES:
            return True
        if name.endswith("_DISABLED") and raw == "1":
            return True
    return False


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _error(code, detail, **extra):
    result = {"error": True, "code": code,
              "disposition": ERROR_DISPOSITIONS[code], "detail": detail}
    result.update(extra)
    return result


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    handle, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _write_json(path: Path, payload) -> None:
    _atomic_write_bytes(
        path, (json.dumps(payload, ensure_ascii=False, indent=2)
               + "\n").encode("utf-8"))


def _artifact_path(governance_dir, goal_id, state_dir=None) -> Path:
    base = Path(state_dir) if state_dir is not None \
        else Path(governance_dir) / STATE_DIR_NAME
    return base / ("{0}.json".format(goal_id))


def _require_goal_id(goal_id):
    goal_id = str(goal_id or "").strip()
    if not _GOAL_ID_RE.match(goal_id):
        return None
    return goal_id


def _default_rules_version() -> str:
    """The plugin's own skill version (checkpoint 规则版本 face).

    Read from the SKILL.md frontmatter next to this module (the live
    key is ``metadata.version``; historical ``version`` and checkpoint-only
    ``active_version`` are supported); unreadable → ``"unknown"`` (disclosed, never
    fabricated)."""
    skill = Path(__file__).resolve().parents[1] / "SKILL.md"
    from resolve_entry import read_skill_version
    return read_skill_version(skill, allow_active_version=True) or "unknown"


def _ledger_summary(governance_dir):
    """Best-effort 账本 face (③): the authority ledger's real status
    keys.  authority_ledger is imported FUNCTION-LOCALLY (the peer-leaf
    pattern — the bridge stays stdlib-only at import time); an
    absent/unreadable ledger is DISCLOSED, never faked.

    P2-3 (review R0): the keys below are the ones ``authority_ledger.
    status`` actually returns (``integrity.lines`` / ``integrity.
    last_seq`` / ``integrity.ok`` — ``status`` has NO ``events_total``
    key; the earlier spelling was a hallucinated constant-null)."""
    try:
        from authority_ledger import status as ledger_status
    except Exception:  # noqa: BLE001 — absence is a disclosed state
        return {"available": False,
                "note": "authority_ledger not importable — checkpoint "
                        "carries no ledger face"}
    try:
        summary = ledger_status(governance_dir)
    except Exception as exc:  # noqa: BLE001 — best-effort face
        return {"available": False, "note": "ledger status failed: {0}"
                                             .format(exc)}
    integrity = summary.get("integrity", {})
    return {
        "available": True,
        "events_lines": integrity.get("lines"),
        "last_seq": integrity.get("last_seq"),
        "integrity_ok": integrity.get("ok"),
        "open_recheck_obligations":
            summary.get("open_recheck_obligations"),
        "open_recheck_obligation_keys":
            summary.get("open_recheck_obligation_keys", []),
    }


# ── ② budget judgment (pure, ≤10ms budget face) ────────────────────────────


def _normalized_limits(new_limits):
    """Map the legacy ``wall_seconds`` alias to ``wall_clock``."""
    limits = {}
    if not isinstance(new_limits, dict):
        return limits
    for dimension, value in new_limits.items():
        key = "wall_clock" if dimension in ("wall_seconds", "seconds") else dimension
        limits[key] = value
    return limits


def _historical_limits(artifact) -> dict:
    """Union every recorded ruling's limits; later entries win.

    Old artifacts may carry only the last ``scope_ruling``; a prior user
    extension is otherwise lost when a later abort overwrites it with an
    empty ``new_limits``.  New writes append to ``scope_ruling_history`` so
    the source inference does not depend on the last decision alone.
    """
    limits = {}
    for ruling in artifact.get("scope_ruling_history") or []:
        if isinstance(ruling, dict):
            limits.update(_normalized_limits(ruling.get("new_limits") or {}))
    scope_ruling = artifact.get("scope_ruling")
    if isinstance(scope_ruling, dict):
        limits.update(_normalized_limits(scope_ruling.get("new_limits") or {}))
    return limits


def _effective_budget_config(artifact) -> dict:
    """Per-dimension config with the effective budget-line source/ratio.

    ``source="user"`` dimensions use the configured limit as the boundary
    (danger_ratio 1.0); ``source="default"`` dimensions use
    ``limit × danger_ratio``.  Legacy records without ``source`` infer user
    from ``native_dsh``, a recorded ruling limit, or a non-default limit
    (the latter is disclosed as ``LEGACY_LIMIT_UNVERIFIED``).
    """
    config = artifact.get("budget_config") or {}
    native = "native_dsh" in artifact
    ruling_limits = _historical_limits(artifact)
    effective = {}
    for dimension, spec in config.items():
        if not isinstance(spec, dict):
            continue
        item = dict(spec)
        source = item.get("source")
        if source not in ("user", "default"):
            default_limit = (DEFAULT_BUDGET_CONFIG.get(dimension) or {}).get("limit")
            configured = item.get("limit")
            if native:
                source = "user"
            elif dimension in ruling_limits:
                source = "user"
                item["limit"] = ruling_limits[dimension]
            elif (default_limit is not None
                  and float(configured or 0) != float(default_limit)):
                source = "user"
                item["legacy_inferred"] = True
            else:
                source = "default"
        item["source"] = source
        if source == "user":
            item["danger_ratio"] = 1.0
        effective[dimension] = item
    return effective


def _source_disclosures(artifact) -> list:
    """Legacy-limit and unmeasured-user-limit disclosures (v9a §6)."""
    effective = _effective_budget_config(artifact)
    try:
        measured = (set(_bound_usage(artifact)) if "intent_sha256" in artifact
                    else set(_usage_values(artifact)))
    except ValueError:
        measured = set()
    usage_sources = artifact.get("usage_source") if isinstance(
        artifact.get("usage_source"), dict) else {}
    disclosures = []
    for dimension, spec in effective.items():
        if spec.get("source") == "user":
            if spec.get("legacy_inferred") and "LEGACY_LIMIT_UNVERIFIED" not in disclosures:
                disclosures.append("LEGACY_LIMIT_UNVERIFIED")
            if dimension not in measured:
                marker = "USER_LIMIT_UNMEASURED:{0}".format(dimension)
                if marker not in disclosures:
                    disclosures.append(marker)
            if ("native_dsh" not in artifact
                    and usage_sources.get(dimension, "unknown") == "unknown"
                    and "MEASUREMENT_SOURCE_UNAVAILABLE" not in disclosures):
                disclosures.append("MEASUREMENT_SOURCE_UNAVAILABLE")
    return disclosures


def _budget_allowance(spec) -> float:
    limit = float(spec.get("limit", 0) or 0)
    if spec.get("source") == "user":
        return limit
    return limit * float(spec.get("danger_ratio", 1.0))


def _measured_usage(rounds=None, tokens=None, seconds=None, cost=None) -> dict:
    measured = {}
    values = {"rounds": rounds, "tokens": tokens,
              "wall_clock": seconds, "cost": cost}
    for dimension, value in values.items():
        if value is not None:
            measured[dimension] = float(value)
    return measured


def judge_budget(*, rounds=None, tokens=None, seconds=None, cost=None,
                 config=None) -> dict:
    """Pure multi-dimension budget classification (no I/O).

    Budget lines are disclosure only (FIX-688): no dimension returns a
    collection recommendation.  With the bridge enabled, ``--action
    judge`` never exits 2 for consumption alone; only the rollback
    switch (``GOVERNANCE_GOAL_BRIDGE=off``) retains the legacy danger
    exit code.  ``zones`` carries only measured dimensions;
    ``unmeasured_dimensions`` names the rest.
    """
    config = config or DEFAULT_BUDGET_CONFIG
    usage = _measured_usage(rounds=rounds, tokens=tokens,
                            seconds=seconds, cost=cost)
    zones = {}
    advisory = []
    for dimension in ("rounds", "tokens", "wall_clock", "cost"):
        if dimension not in usage:
            continue
        spec = config.get(dimension)
        if not isinstance(spec, dict):
            continue
        limit = float(spec.get("limit", 0) or 0)
        if limit <= 0:
            continue
        effective = dict(spec)
        if effective.get("source") == "user":
            effective["danger_ratio"] = 1.0
        share = usage[dimension] / limit
        if share >= float(effective.get("danger_ratio", 1.0)):
            zone = "danger"
            advisory.append(dimension)
        elif share >= float(effective.get("warn_ratio", 1.0)):
            zone = "warning"
        else:
            zone = "safe"
        zones[dimension] = {
            "used": usage[dimension], "limit": limit,
            "share": round(share, 4), "zone": zone,
            "source": effective.get("source", "default"),
        }
    unmeasured = sorted(
        dimension for dimension, spec in config.items()
        if isinstance(spec, dict) and dimension not in zones)
    return {
        "zones": zones,
        "any_danger": bool(advisory),
        "recommended_transition": None,
        "advisory_dimensions": advisory,
        "unmeasured_dimensions": unmeasured,
        "usage_source": {dimension: "unknown" for dimension in unmeasured},
        "judged_at": _now_iso(),
    }


def render_switch_menu_text() -> str:
    """Grep-anchor rendering of the closed switch menu."""
    lines = ["# FIX-688 switch menu (config data)"]
    for item in SWITCH_MENU:
        lines.append("switch_menu={0}:{1}".format(item["id"],
                                                  item["description"]))
    return "\n".join(lines) + "\n"


def render_thresholds_text(config=None) -> str:
    """Grep-anchor rendering of the budget/path thresholds."""
    config = config or DEFAULT_BUDGET_CONFIG
    lines = ["# FEAT-097 goal-bridge danger-zone thresholds "
             "(config data — 调整不动状态机)"]
    for dimension in ("rounds", "tokens", "wall_clock", "cost"):
        spec = config.get(dimension, {})
        lines.append(
            "dimension={0} limit={1} warn_ratio={2} danger_ratio={3}"
            .format(dimension, spec.get("limit"),
                    spec.get("warn_ratio"), spec.get("danger_ratio")))
    lines.append("path_stagnation_rounds={0}".format(PATH_STAGNATION_ROUNDS))
    lines.append("path_park_after_empty_paths={0}"
                 .format(PATH_PARK_AFTER_EMPTY_PATHS))
    lines.append("rule=budget-line-with-progress->remind; "
                 "budget-line-no-result->path-switch; "
                 "stagnation->path-switch; "
                 "empty-paths>=3 or segment-menu-exhausted->PARKED; "
                 "warning=signal-only")
    return "\n".join(lines) + "\n" + render_switch_menu_text()


def _budget_number(value, label, *, integral=False, positive=False):
    try:
        valid = (type(value) in (int, float) and math.isfinite(value)
                 and (value > 0 if positive else value >= 0)
                 and (not integral or value == int(value)))
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"invalid budget value for {label}: expected a finite "
                         "nonnegative measurement or a positive limit")
    return value


def _bound_usage(artifact):
    consumption = artifact["budget_consumption"]
    if not isinstance(consumption, dict):
        raise ValueError("invalid budget_consumption")
    used = {}
    for dimension, record in consumption.items():
        if dimension not in artifact["budget_config"] or not isinstance(record, dict):
            raise ValueError(f"invalid budget dimension: {dimension!r}")
        used[dimension] = _budget_number(
            record.get("used"), dimension,
            integral=DIMENSION_FIELDS[dimension][1] is int)
    return used


def _judge_bound_usage(used, config):
    judged = judge_budget(
        **{DIMENSION_FIELDS[key][0]: value for key, value in used.items()},
        config=config)
    zones = {}
    for key, value in used.items():
        zone = judged["zones"][key]
        _budget_number(zone["share"], f"{key} share")
        zones[key] = {**zone, "used": value}
    judged["zones"] = zones
    return judged


def _intent_fields(intent, contract_sha256):
    if not isinstance(intent, str) or not intent.strip():
        raise ValueError("original intent must be nonempty text")
    if not isinstance(contract_sha256, str) or not _SHA256_RE.fullmatch(contract_sha256):
        raise ValueError("invalid delivery contract SHA-256")
    return {"original_intent": intent,
            "intent_sha256": hashlib.sha256(intent.encode("utf-8")).hexdigest(),
            "contract_sha256": contract_sha256}


def _validate_obligations(obligations):
    if not isinstance(obligations, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("obligation_id"), str)
        or not item["obligation_id"].strip() for item in obligations
    ):
        raise ValueError("obligations must be a list of records with nonempty obligation IDs")


def _validate_scope_rulings(artifact):
    """Reject malformed ruling history before source inference reads it."""
    history = artifact.get("scope_ruling_history")
    if history is not None and not isinstance(history, list):
        raise ValueError("scope_ruling_history must be a list")
    for ruling in history or []:
        if not isinstance(ruling, dict):
            raise ValueError("scope_ruling_history entries must be records")
        limits = ruling.get("new_limits")
        if limits is None:
            continue
        if not isinstance(limits, dict):
            raise ValueError("scope ruling new_limits must be a mapping")
        for dimension, value in limits.items():
            if (not isinstance(dimension, str) or type(value) not in (int, float)
                    or not math.isfinite(float(value))):
                raise ValueError("scope ruling new_limits values must be finite numbers")
    scope_ruling = artifact.get("scope_ruling")
    if scope_ruling is not None and not isinstance(scope_ruling, dict):
        raise ValueError("scope_ruling must be a record")


def _valid_native_session_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and value.isprintable() and value == value.strip())


def _valid_native_revision(value):
    return type(value) is int and 1 <= value < 2**53


def _validate_native_dsh(scope):
    if (not isinstance(scope, dict) or scope.keys() != {"session_id", "revision", "profile_sha256"}
            or not _valid_native_session_id(scope["session_id"])
            or not _valid_native_revision(scope["revision"])
            or not isinstance(scope["profile_sha256"], str)
            or not _SHA256_RE.fullmatch(scope["profile_sha256"])):
        raise ValueError("invalid DSH native goal binding")


def _validate_direct_work(work):
    if not isinstance(work, dict) or work.keys() != {
        "work_package_id", "criterion_id", "preflight_receipt_sha256",
    }:
        raise ValueError("invalid DSH direct work reference")
    for field in ("work_package_id", "criterion_id"):
        if not isinstance(work[field], str) or not _GOAL_ID_RE.fullmatch(work[field]):
            raise ValueError("invalid DSH direct work identity")
    fingerprint = work["preflight_receipt_sha256"]
    if not isinstance(fingerprint, str) or not _SHA256_RE.fullmatch(fingerprint):
        raise ValueError("invalid DSH direct work receipt SHA-256")


_TREE_COUNTS = {"sessions", "open_steps", "missing_sessions", "missing_usage", "flush_failures"}


def _validate_tree_observation(observation):
    if (not isinstance(observation, dict) or observation.keys() != _TREE_COUNTS
            or any(type(value) is not int or not 0 <= value < 2**53 for value in observation.values())
            or observation["sessions"] < 1):
        raise ValueError("invalid DSH goal tree observation")


def _validate_tree_stop(stop):
    if (not isinstance(stop, dict)
            or stop.keys() not in ({"id", "revision", "status", "dimensions", "observation"},
                                   {"id", "revision", "status", "dimensions", "observation", "resumed_revision"})
            or not isinstance(stop["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", stop["id"])
            or not _valid_native_revision(stop["revision"])
            or stop["status"] not in ("PENDING", "SETTLED", "INCOMPLETE")
            or stop["dimensions"] not in (["tokens"], ["wall_clock"], ["tokens", "wall_clock"])):
        raise ValueError("invalid DSH goal tree stop")
    if "resumed_revision" in stop and (stop["status"] == "PENDING"
            or not _valid_native_revision(stop["resumed_revision"]) or stop["resumed_revision"] <= stop["revision"]):
        raise ValueError("invalid DSH goal tree resume revision")
    _validate_tree_observation(stop["observation"])
    unknown = any(stop["observation"][name] for name in _TREE_COUNTS - {"sessions"})
    if ((stop["status"] == "SETTLED" and unknown)
            or (stop["status"] == "INCOMPLETE" and not unknown)):
        raise ValueError("tree settlement status disagrees with observation")


def _validate_path_state(path_state):
    if not isinstance(path_state, dict):
        raise ValueError("invalid path_state")
    if not isinstance(path_state.get("current_path_id"), str) or not path_state["current_path_id"]:
        raise ValueError("invalid current path id")
    paths = path_state.get("paths")
    if not isinstance(paths, list) or not paths:
        raise ValueError("invalid path records")
    for record in paths:
        if not isinstance(record, dict) or not isinstance(record.get("path_id"), str):
            raise ValueError("invalid path record")
        if record.get("switch_type") not in (None, *_SWITCH_IDS):
            raise ValueError("invalid path switch type")
    if path_state.get("switch_pending") and not isinstance(path_state.get("pending_switch"), dict):
        raise ValueError("switch_pending requires pending_switch")
    if path_state.get("parked") and not isinstance(path_state.get("handoff"), dict):
        raise ValueError("parked requires a handoff")


def _validate_bound_artifact(artifact):
    if type(artifact["revision"]) is not int or artifact["revision"] < 0:
        raise ValueError("invalid goal revision")
    if not isinstance(artifact["task_ref"], str) or not all(
        isinstance(artifact[key], list) for key in ("transition_history", "unauthorized_attempts")
    ):
        raise ValueError("invalid goal task reference or history")
    _validate_obligations(artifact["obligations"])
    _validate_scope_rulings(artifact)
    config = artifact["budget_config"]
    if not isinstance(config, dict) or not config or config.keys() - DIMENSION_FIELDS.keys():
        raise ValueError("invalid goal budget configuration")
    _bound_usage(artifact)
    for dimension, spec in config.items():
        if not isinstance(spec, dict):
            raise ValueError(f"invalid budget configuration for {dimension}")
        limit = _budget_number(spec.get("limit"), dimension, positive=True)
        warn = _budget_number(spec.get("warn_ratio"), f"{dimension} warn_ratio")
        danger = _budget_number(spec.get("danger_ratio"), f"{dimension} danger_ratio")
        if danger <= warn:
            raise ValueError(f"danger ratio must exceed warning ratio for {dimension}")
        if spec.get("source") not in (None, "user", "default"):
            raise ValueError(f"invalid budget source for {dimension}")
        _budget_number(float(limit) * float(danger), f"{dimension} danger threshold", positive=True)
    if "path_state" in artifact:
        _validate_path_state(artifact["path_state"])
    watermark = artifact.get("progress_watermark")
    if watermark is not None and not isinstance(watermark, dict):
        raise ValueError("invalid progress watermark")
    if "usage_source" in artifact and not isinstance(artifact["usage_source"], dict):
        raise ValueError("invalid usage source")


# ── artifact load/init ──────────────────────────────────────────────────────


def _new_artifact(goal_id, config) -> dict:
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "goal_id": goal_id,
        "task_ref": "",
        "state": "RUNNING",
        "revision": 0,
        "rules_version": _default_rules_version(),
        "budget_config": json.loads(json.dumps(config)),
        "budget_consumption": {},
        "ledger": {"available": False},
        "obligations": [],
        "scope_ruling": None,
        "transition_history": [],
        "unauthorized_attempts": [],
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


def _load_artifact(path: Path, goal_id, config):
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if not path.is_symlink():
            return _new_artifact(goal_id, config), None
        return None, _error(CODE_SCHEMA_VIOLATION, f"checkpoint artifact link is unreadable: {exc}")
    except (OSError, ValueError, RecursionError) as exc:
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact unreadable ({0}): {1} — refusing "
            "fail-closed; fix or remove the file".format(path, exc))
    if not isinstance(loaded, dict) or loaded.get("goal_id") != goal_id:
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact at {0} is not goal {1!r} — refusing "
            "fail-closed".format(path, goal_id))
    if loaded.get("state") not in STATES:
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact carries unknown state {0!r} (closed "
            "set: {1})".format(loaded.get("state"), list(STATES)))
    artifact = _new_artifact(goal_id,
                             loaded.get("budget_config") or config)
    for key in ("task_ref", "state", "revision", "rules_version",
                "budget_config", "budget_consumption", "ledger",
                "obligations", "scope_ruling", "transition_history",
                "unauthorized_attempts", "created_at",
                "path_state", "progress_watermark", "usage_source",
                "scope_ruling_history"):
        if key in loaded:
            artifact[key] = loaded[key]
    try:
        _validate_scope_rulings(artifact)
    except ValueError as exc:
        return None, _error(CODE_SCHEMA_VIOLATION,
                            "invalid goal artifact: {0}".format(exc))
    if any(key in loaded for key in (*_INTENT_FIELDS, "native_dsh", "tree_stop", "direct_work")):
        try:
            if type(loaded.get("schema_version")) is not int or loaded["schema_version"] != ARTIFACT_SCHEMA_VERSION:
                raise ValueError("invalid goal artifact schema version")
            if artifact.keys() - loaded.keys():
                raise ValueError("bound goal artifact is missing required state fields")
            fields = _intent_fields(loaded.get("original_intent"), loaded.get("contract_sha256"))
            if fields["intent_sha256"] != loaded.get("intent_sha256"):
                raise ValueError("original intent SHA-256 mismatch")
            saved_checkpoint = loaded.get("checkpoint_materialized")
            if type(saved_checkpoint) is not bool:
                raise ValueError("invalid checkpoint_materialized flag")
            _validate_bound_artifact(artifact)
            if "native_dsh" in loaded:
                _validate_native_dsh(loaded["native_dsh"])
                artifact["native_dsh"] = loaded["native_dsh"]
            if "direct_work" in loaded:
                if "native_dsh" not in artifact:
                    raise ValueError("direct work requires a native goal binding")
                _validate_direct_work(loaded["direct_work"])
                artifact["direct_work"] = loaded["direct_work"]
            if "tree_stop" in loaded:
                stop = loaded["tree_stop"]
                _validate_tree_stop(stop)
                if ("native_dsh" not in artifact
                        or stop.get("resumed_revision", stop["revision"]) > artifact["native_dsh"]["revision"]
                        or (stop["status"] == "PENDING" and artifact["state"] == "RUNNING"
                            and "path_state" not in loaded)):
                    raise ValueError("tree stop does not match native goal state")
                artifact["tree_stop"] = stop
        except ValueError as exc:
            return None, _error(CODE_SCHEMA_VIOLATION, f"invalid bound goal artifact: {exc}")
        artifact.update(fields)
        artifact["checkpoint_materialized"] = saved_checkpoint
    return artifact, None


def _trim(artifact) -> None:
    artifact["transition_history"] = \
        artifact["transition_history"][-_MAX_HISTORY:]
    artifact["unauthorized_attempts"] = \
        artifact["unauthorized_attempts"][-_MAX_UNAUTHORIZED:]
    path_state = artifact.get("path_state")
    if isinstance(path_state, dict):
        path_state["refusal_history"] = \
            (path_state.get("refusal_history") or [])[-_MAX_REFUSALS:]
        path_state["handoff_history"] = \
            (path_state.get("handoff_history") or [])[-_MAX_HISTORY:]
    history = artifact.get("scope_ruling_history")
    if isinstance(history, list):
        artifact["scope_ruling_history"] = history[-_MAX_HISTORY:]


def _save(path: Path, artifact) -> None:
    artifact["updated_at"] = _now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    _trim(artifact)
    _write_json(path, artifact)


def _current_contract_sha256(governance_dir, goal):
    from delivery_acceptance import contract_for_goal

    return contract_for_goal(Path(governance_dir).parent, goal)["contract_sha256"]


def bind_delivery_unit(governance_dir, goal, intent, contract, digest):
    """Use the native goal identity and the independently verifiable delivery criteria."""
    from loop_workflow import start

    if contract["goal_id"] != goal:
        raise ValueError("delivery contract belongs to a different goal")
    criteria = "\n".join(f"{key}: {label}" for key, label in sorted(contract["criteria"].items()))
    return start(Path(governance_dir).parent, unit_id=goal, task=goal, goal=intent,
                 acceptance=criteria, tier="middle", gate="G9", delivery_goal=goal,
                 delivery_contract_sha256=digest)


def bind_intent(goal_id, *, intent, governance_dir, state_dir=None, timeout_seconds=10.0):
    """Freeze the exact user intent and current delivery contract for this goal."""
    if bridge_disabled():
        return _error(CODE_SCHEMA_VIOLATION, "goal bridge is disabled; intent binding is unavailable",
                      gate_disabled=True)
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION, f"invalid goal_id: {goal_id!r}")
    from governance_store import StoreError, _TargetLock

    path = _artifact_path(governance_dir, goal, state_dir)
    try:
        with _TargetLock(path, timeout_seconds):
            artifact, err = _load_artifact(path, goal, DEFAULT_BUDGET_CONFIG)
            if err is not None:
                return err
            import delivery_acceptance as acceptance

            project_root = Path(governance_dir).parent
            contract, digest = acceptance._contract(acceptance._project_path(project_root, acceptance.CONTRACT))
            fields = _intent_fields(intent, digest)
            already_bound = "intent_sha256" in artifact
            if already_bound:
                if any(artifact[key] != fields[key] for key in _INTENT_FIELDS):
                    return _error(CODE_SCHEMA_VIOLATION,
                                  "goal intent or contract changed; bind an explicitly new goal")
            if not already_bound:
                _validate_bound_artifact(artifact)
            unit = bind_delivery_unit(governance_dir, goal, intent, contract, digest)
            if not already_bound:
                artifact.update(fields)
                artifact["checkpoint_materialized"] = artifact["state"] in ("CHECKPOINTED", "BLOCKED")
                _save(path, artifact)
            return {"goal_id": goal, "unit_id": unit["flow_unit_id"], "state": artifact["state"],
                    "revision": artifact["revision"], "idempotent": already_bound, **fields}
    except StoreError as exc:
        return _error(CODE_LOCK_CONTENTION,
                      f"goal artifact lock busy: {exc.payload.get('detail', str(exc))}")
    except (OSError, ValueError) as exc:
        return _error(CODE_SCHEMA_VIOLATION, f"cannot bind goal intent: {exc}")


def _transition(artifact, trigger, *, note="") -> str:
    """Apply the DATA-table transition (fail-closed on unknown edges)."""
    edge = (artifact["state"], trigger)
    target = STATE_TRANSITIONS.get(edge)
    if target is None:
        raise LookupError(edge)
    artifact["transition_history"].append({
        "from": artifact["state"], "to": target,
        "trigger": trigger, "at": _now_iso(), "note": note,
    })
    artifact["state"] = target
    return target


def _append_history(artifact, trigger, *, note="", **extra):
    artifact["transition_history"].append({
        "from": artifact["state"], "to": artifact["state"],
        "trigger": trigger, "at": _now_iso(), "note": note, **extra,
    })


# ── path state helpers ──────────────────────────────────────────────────────


def _usage_values(artifact) -> dict:
    used = {}
    consumption = artifact.get("budget_consumption")
    if not isinstance(consumption, dict):
        return used
    for dimension, record in consumption.items():
        if isinstance(record, dict) and type(record.get("used")) in (int, float):
            used[dimension] = float(record["used"])
    return used


def _new_path_record(artifact, *, path_id, switch_type, idea,
                     stagnation_evidence="", attempted_paths=None,
                     trigger_reason=None, trigger_id=None) -> dict:
    used = _usage_values(artifact)
    config = _effective_budget_config(artifact)
    baseline = {dimension: used.get(dimension, 0.0)
                for dimension in _BUDGET_LINE_DIMENSIONS}
    allowance = {
        dimension: (_budget_allowance(config[dimension])
                    if dimension in config else 0.0)
        for dimension in _BUDGET_LINE_DIMENSIONS
    }
    lines = {dimension: baseline[dimension] + allowance[dimension]
             for dimension in _BUDGET_LINE_DIMENSIONS}
    return {
        "path_id": path_id,
        "switch_type": switch_type,
        "idea": idea or "",
        "stagnation_evidence": stagnation_evidence or "",
        "attempted_paths": list(attempted_paths or []),
        "trigger_reason": trigger_reason,
        "trigger_id": trigger_id,
        "recorded_at": _now_iso(),
        "started_at": _now_iso(),
        "ended_at": None,
        "ended_reason": None,
        "work_rounds": 0,
        "accepted_results": 0,
        "budget_triggered": {dimension: False
                             for dimension in _BUDGET_LINE_DIMENSIONS},
        "path_start_usage": baseline,
        "budget_allowance": allowance,
        "budget_lines": lines,
        "round_limit_extensions": [],
    }


def _fresh_path_state(artifact) -> dict:
    initial = _new_path_record(
        artifact, path_id="path-1", switch_type=None, idea="",
        trigger_reason=None, trigger_id=None)
    return {
        "current_path_id": "path-1",
        "paths": [initial],
        "consecutive_empty_paths": 0,
        "path_has_accepted": False,
        "switch_pending": False,
        "pending_switch": None,
        "parked": False,
        "handoff": None,
        "handoff_history": [],
        "refusals": 0,
        "refusal_history": [],
        "round_limit_extensions": [],
        "last_recovery_revision": 0,
        "empty_segment_path_ids": ["path-1"],
    }


def _as_path_state(artifact) -> dict:
    """Normalized in-memory view; mutating callers save, read-only don't."""
    path_state = artifact.get("path_state")
    if not isinstance(path_state, dict) or not isinstance(path_state.get("paths"), list) \
            or not path_state["paths"]:
        path_state = _fresh_path_state(artifact)
        artifact["path_state"] = path_state
        return path_state
    defaults = {
        "consecutive_empty_paths": 0,
        "path_has_accepted": False,
        "switch_pending": False,
        "pending_switch": None,
        "parked": False,
        "handoff": None,
        "handoff_history": [],
        "refusals": 0,
        "refusal_history": [],
        "round_limit_extensions": [],
        "last_recovery_revision": 0,
        "empty_segment_path_ids": [path_state["current_path_id"]],
    }
    for key, value in defaults.items():
        path_state.setdefault(key, value)
    for path in path_state["paths"]:
        path.setdefault("stagnation_evidence", "")
        path.setdefault("attempted_paths", [])
        path.setdefault("work_rounds", 0)
        path.setdefault("accepted_results", 0)
        path.setdefault("round_limit_extensions", [])
        path.setdefault("budget_triggered",
                        {dimension: False
                         for dimension in _BUDGET_LINE_DIMENSIONS})
        path.setdefault("path_start_usage",
                        {dimension: 0.0
                         for dimension in _BUDGET_LINE_DIMENSIONS})
        path.setdefault("budget_allowance",
                        {dimension: 0.0
                         for dimension in _BUDGET_LINE_DIMENSIONS})
        path.setdefault("budget_lines",
                        {dimension: 0.0
                         for dimension in _BUDGET_LINE_DIMENSIONS})
    return path_state


def _current_path(path_state) -> dict:
    for path in path_state["paths"]:
        if path.get("path_id") == path_state.get("current_path_id"):
            return path
    return path_state["paths"][-1]


def _refresh_path_budget(artifact) -> None:
    """Recompute untriggered budget lines after a config change."""
    path_state = _as_path_state(artifact)
    config = _effective_budget_config(artifact)
    for path in path_state["paths"]:
        for dimension in _BUDGET_LINE_DIMENSIONS:
            if dimension not in config:
                continue
            path["budget_allowance"][dimension] = _budget_allowance(config[dimension])
            if not path["budget_triggered"].get(dimension):
                baseline = float(path["path_start_usage"].get(dimension, 0.0))
                path["budget_lines"][dimension] = baseline + path["budget_allowance"][dimension]


def _path_budget_summary(artifact) -> dict:
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    config = _effective_budget_config(artifact)
    used = _usage_values(artifact)
    summary = {"path_id": path.get("path_id")}
    for dimension in _BUDGET_LINE_DIMENSIONS:
        if dimension not in config:
            continue
        baseline = float(path["path_start_usage"].get(dimension, 0.0))
        allowance = float(path["budget_allowance"].get(dimension, 0.0))
        summary[dimension] = {
            "baseline": baseline,
            "allowance": allowance,
            "line": float(path["budget_lines"].get(dimension, baseline + allowance)),
            "used": used.get(dimension),
            "triggered": bool(path["budget_triggered"].get(dimension)),
        }
    return summary


def _progress_summary(artifact) -> dict:
    path_state = _as_path_state(artifact)
    watermark = artifact.get("progress_watermark") or {}
    return {
        "current_path_id": path_state.get("current_path_id"),
        "paths": [
            {
                "path_id": path.get("path_id"),
                "switch_type": path.get("switch_type"),
                "idea": path.get("idea", ""),
                "work_rounds": path.get("work_rounds", 0),
                "accepted_results": path.get("accepted_results", 0),
                "ended_reason": path.get("ended_reason"),
                "stagnation_evidence": path.get("stagnation_evidence", ""),
            }
            for path in path_state["paths"]
        ],
        "refusals": path_state.get("refusals", 0),
        "switch_pending": bool(path_state.get("switch_pending")),
        "parked": bool(path_state.get("parked")),
        "handoff": path_state.get("handoff"),
        "round_limit_extensions": path_state.get("round_limit_extensions", []),
        "last_recovery_revision": path_state.get("last_recovery_revision", 0),
        "no_result_streak": int(watermark.get("no_result_streak", 0) or 0),
    }


# ── progress evidence (bound goals; v4 §3.4) ────────────────────────────────


def _read_runtime(governance_dir):
    path = Path(governance_dir) / "flow-unit-runtime.json"
    try:
        raw = path.read_bytes()
        if len(raw) > 8 * 1024 * 1024:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("flow_units"), list):
        return None
    units = {}
    for unit in data["flow_units"]:
        if isinstance(unit, dict) and isinstance(unit.get("flow_unit_id"), str):
            units[unit["flow_unit_id"]] = unit
    return units


def _scope_unit_ids(units, goal, artifact, governance_dir):
    """Self unit + descendants + goal_link work units (best effort)."""
    scope = {goal}
    changed = True
    while changed:
        changed = False
        for unit_id, unit in units.items():
            if unit_id not in scope and unit.get("parent_unit_id") in scope:
                scope.add(unit_id)
                changed = True
    if "contract_sha256" in artifact:
        try:
            from execution_packet import read_goal_packets
            packets, _ = read_goal_packets(Path(governance_dir))
        except Exception:  # noqa: BLE001 — packet source unavailable
            packets = {}
        for packet in packets.values():
            if not isinstance(packet, dict):
                continue
            link = packet.get("goal_link")
            if (not isinstance(link, dict) or link.get("goal_id") != goal
                    or link.get("contract_sha256") != artifact.get("contract_sha256")):
                continue
            for unit in packet.get("work_units") or []:
                if isinstance(unit, dict) and isinstance(unit.get("flow_unit_id"), str):
                    scope.add(unit["flow_unit_id"])
    return scope


def _unit_progress(unit) -> dict:
    history = unit.get("gate_history")
    if not isinstance(history, list):
        history = []
    approved = sum(
        1 for item in history
        if isinstance(item, dict) and item.get("result") == "APPROVED"
        and item.get("decision") in ("advance", "exit"))
    gate_state = unit.get("gate_state") if isinstance(unit.get("gate_state"), dict) else {}
    loop_state = unit.get("loop_state") if isinstance(unit.get("loop_state"), dict) else {}
    completed = (unit.get("runtime_status") == "completed"
                 or (gate_state.get("status") == "passed"
                     and gate_state.get("last_result") == "APPROVED"))
    last_result = gate_state.get("last_result")
    if not last_result and history:
        last = history[-1]
        if isinstance(last, dict):
            last_result = last.get("result")
    review_active = (last_result == "NEEDS_CHANGE"
                     or loop_state.get("last_gate_result") == "NEEDS_CHANGE")
    return {"gate_count": len(history), "approved_count": approved,
            "completed": bool(completed), "review_active": review_active,
            "last_result": last_result}


def _delivery_verdict(artifact, goal, governance_dir) -> dict | None:
    if "contract_sha256" not in artifact:
        return None
    try:
        from delivery_acceptance import evaluate_delivery_acceptance
        return evaluate_delivery_acceptance(
            Path(governance_dir).parent, goal_id=goal)
    except (OSError, ValueError, RecursionError):
        return None


def _delivery_pass(artifact, goal, governance_dir) -> bool:
    verdict = _delivery_verdict(artifact, goal, governance_dir)
    return bool(verdict and verdict.get("pass")
                and verdict.get("contract_sha256") == artifact.get("contract_sha256"))


def _progress_snapshot(artifact, goal, governance_dir) -> dict:
    """Read runtime/receipt facts and compare them with the watermark."""
    units = _read_runtime(governance_dir) or {}
    scope = _scope_unit_ids(units, goal, artifact, governance_dir)
    snapshot = {}
    for unit_id in scope:
        unit = units.get(unit_id)
        if unit is not None:
            snapshot[unit_id] = _unit_progress(unit)
    self_unit = units.get(goal)
    runtime_readable = bool(units) and self_unit is not None
    visible = runtime_readable and (
        any(unit_id != goal for unit_id in snapshot)
        or bool((self_unit or {}).get("gate_history")))
    delivery_verdict = _delivery_verdict(artifact, goal, governance_dir)
    delivery = bool(delivery_verdict and delivery_verdict.get("pass")
                    and delivery_verdict.get("contract_sha256") == artifact.get("contract_sha256"))
    watermark = artifact.get("progress_watermark") or {}
    previous_units = watermark.get("units") if isinstance(watermark.get("units"), dict) else {}
    accepted_since = {}
    gate_event = False
    review_active = False
    for unit_id, current in snapshot.items():
        previous = previous_units.get(unit_id) or {}
        if current["gate_count"] > int(previous.get("gate_count", 0) or 0):
            gate_event = True
        if (current["approved_count"] > int(previous.get("approved_count", 0) or 0)
                or (current["completed"] and not previous.get("completed"))):
            accepted_since[unit_id] = current
        review_active = review_active or current["review_active"]
    accepted_evidence = bool(delivery) or any(
        current["approved_count"] or current["completed"]
        for current in snapshot.values())
    accepted_new = ((delivery and not watermark.get("delivery_pass"))
                    or bool(accepted_since))
    return {
        "units": units,
        "scope": sorted(scope),
        "snapshot": snapshot,
        "visible": visible,
        "delivery_pass": delivery,
        "delivery_verdict": delivery_verdict,
        "accepted_evidence": accepted_evidence,
        "accepted_new": accepted_new,
        "accepted_since": accepted_since,
        "gate_event": gate_event,
        "active_review": review_active,
    }


def _accepted_after_marker(progress, marker) -> bool:
    marker = marker or {}
    if progress["delivery_pass"] and not marker.get("delivery_pass"):
        return True
    units = marker.get("units") if isinstance(marker.get("units"), dict) else {}
    for unit_id, current in progress["snapshot"].items():
        previous = units.get(unit_id) or {}
        if (current["approved_count"] > int(previous.get("approved_count", 0) or 0)
                or (current["completed"] and not previous.get("completed"))):
            return True
    return False


def _marker_from_watermark(artifact) -> dict:
    watermark = artifact.get("progress_watermark") or {}
    return {
        "delivery_pass": bool(watermark.get("delivery_pass")),
        "units": watermark.get("units") if isinstance(watermark.get("units"), dict) else {},
    }


def _record_accepted(artifact, path_state) -> None:
    path = _current_path(path_state)
    path["accepted_results"] = int(path.get("accepted_results", 0)) + 1
    path_state["path_has_accepted"] = True
    path_state["consecutive_empty_paths"] = 0
    path_state["empty_segment_path_ids"] = []
    watermark = artifact.get("progress_watermark")
    if isinstance(watermark, dict):
        watermark["no_result_streak"] = 0


def _baseline_watermark(artifact, progress, current_rounds) -> None:
    artifact["progress_watermark"] = {
        "record_seq": 1,
        "rounds_used": current_rounds,
        "units": progress["snapshot"],
        "delivery_pass": progress["delivery_pass"],
        "no_result_streak": 0,
        "usage": _usage_values(artifact),
    }


def _advance_watermark(artifact, progress, current_rounds, round_delta) -> None:
    watermark = artifact.setdefault("progress_watermark", {})
    streak = int(watermark.get("no_result_streak", 0) or 0)
    if progress["accepted_new"]:
        streak = 0
    elif progress["gate_event"] or progress["active_review"]:
        streak = streak
    else:
        streak += max(0, int(round_delta))
    previous_rounds = watermark.get("rounds_used")
    watermark.update({
        "record_seq": int(watermark.get("record_seq", 0) or 0) + 1,
        "rounds_used": current_rounds if current_rounds is not None else previous_rounds,
        "units": progress["snapshot"],
        "delivery_pass": progress["delivery_pass"],
        "no_result_streak": streak,
        "usage": _usage_values(artifact),
    })


def _round_delta(artifact, progress, current_rounds, measurements) -> int:
    watermark = artifact.get("progress_watermark") or {}
    previous = watermark.get("rounds_used")
    if current_rounds is not None and previous is not None:
        return max(0, int(current_rounds) - int(previous))
    config = _effective_budget_config(artifact)
    source = (config.get("rounds") or {}).get("source", "default")
    if source == "user":
        return 1
    previous_usage = watermark.get("usage") if isinstance(watermark.get("usage"), dict) else {}
    current_usage = _usage_values(artifact)
    advanced = any(float(current_usage.get(dimension, 0) or 0)
                   > float(previous_usage.get(dimension, 0) or 0)
                   for dimension in current_usage)
    if progress["gate_event"] or progress["accepted_new"] or advanced:
        return 1
    return 0


def _gate_event_refs(progress) -> list:
    """Bounded gate-event references for a handoff evidence record."""
    events = []
    if not isinstance(progress, dict):
        return events
    units = progress.get("units") or {}
    for unit_id in progress.get("scope") or []:
        unit = units.get(unit_id)
        if not isinstance(unit, dict):
            continue
        for entry in unit.get("gate_history") or []:
            if not isinstance(entry, dict):
                continue
            events.append({
                "unit_id": unit_id,
                "gate": entry.get("gate"),
                "result": entry.get("result"),
                "decision": entry.get("decision"),
                "evidence_ref": entry.get("evidence_ref"),
            })
    return events[-20:]


def _handoff_evidence(artifact, progress, reason, source, used_lines) -> dict:
    """v9 §2.3 handoff evidence: watermark, gate events, delivery receipt."""
    watermark = artifact.get("progress_watermark") or {}
    delivery_pass = bool((progress or {}).get("delivery_pass"))
    from delivery_acceptance import RECEIPT
    return {
        "reason": reason,
        "no_result_streak": watermark.get("no_result_streak", 0),
        "budget": used_lines,
        "trigger": source,
        "gate_events": _gate_event_refs(progress),
        "delivery_receipt": {
            "path": RECEIPT,
            "pass": delivery_pass,
            "contract_sha256": artifact.get("contract_sha256"),
        },
        "progress_watermark": {
            "record_seq": watermark.get("record_seq"),
            "rounds_used": watermark.get("rounds_used"),
            "delivery_pass": bool(watermark.get("delivery_pass")),
            "no_result_streak": watermark.get("no_result_streak", 0),
        },
    }


def _path_trigger(artifact, reason, advisory_dimensions, *, source="record",
                  progress=None) -> dict:
    """End the current path and either wait for a switch or park the goal."""
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    path["ended_at"] = _now_iso()
    path["ended_reason"] = reason
    if path_state.get("path_has_accepted"):
        # The path did produce an accepted result; it is not an empty path.
        path_state["consecutive_empty_paths"] = 0
        path_state["empty_segment_path_ids"] = []
    else:
        path_state["consecutive_empty_paths"] = (
            int(path_state.get("consecutive_empty_paths", 0) or 0) + 1)
        if path["path_id"] not in path_state.get("empty_segment_path_ids", []):
            path_state["empty_segment_path_ids"] = list(
                path_state.get("empty_segment_path_ids", [])) + [path["path_id"]]
    segment = [item for item in path_state["paths"]
               if item.get("path_id") in path_state.get("empty_segment_path_ids", [])]
    used_types = {item.get("switch_type") for item in segment
                  if item.get("switch_type")}
    unused = [item["id"] for item in SWITCH_MENU if item["id"] not in used_types]
    trigger_id = os.urandom(6).hex()
    config = _effective_budget_config(artifact)
    used = _usage_values(artifact)
    lines = {dimension: path["budget_lines"].get(dimension)
             for dimension in _BUDGET_LINE_DIMENSIONS}
    used_lines = {dimension: {"used": used.get(dimension),
                              "line": lines.get(dimension)}
                  for dimension in _BUDGET_LINE_DIMENSIONS
                  if dimension in config}
    marker = _marker_from_watermark(artifact)
    dead_end = (int(path_state["consecutive_empty_paths"]) >= PATH_PARK_AFTER_EMPTY_PATHS
                or not unused)
    if dead_end:
        path_state["switch_pending"] = False
        path_state["pending_switch"] = None
        path_state["parked"] = True
        handoff = {
            "handoff_id": os.urandom(8).hex(),
            "goal_id": artifact.get("goal_id"),
            "trigger_id": trigger_id,
            "original_intent": artifact.get("original_intent", ""),
            "tried_paths": [
                {key: item.get(key) for key in (
                    "path_id", "switch_type", "idea", "accepted_results",
                    "work_rounds", "started_at", "ended_at", "ended_reason",
                    "stagnation_evidence")}
                for item in segment
            ],
            "evidence": _handoff_evidence(
                artifact, progress, reason, source, used_lines),
            "suggested_switch_types": list(unused),
            "suggestion": "建议从未尝试的换法里选一条新思路，或由用户给新信息",
            "resume_condition": "用户正文给新信息或改目标，或协调者带新证据登记新路径",
            "needs_user_decision": None,
            "parked_at": _now_iso(),
            "accepted_at_park": marker,
        }
        path_state["handoff"] = handoff
        _transition(artifact, "park", note=reason)
        return {"result": "parked", "reason": reason, "trigger_id": trigger_id,
                "handoff": handoff, "suggested_switch_types": list(unused)}
    path_state["switch_pending"] = True
    path_state["parked"] = False
    pending = {
        "trigger_id": trigger_id,
        "reason": reason,
        "path_id": path.get("path_id"),
        "advisory_dimensions": list(advisory_dimensions),
        "budget": used_lines,
        "triggered_at": _now_iso(),
        "accepted_at_trigger": marker,
    }
    path_state["pending_switch"] = pending
    _append_history(artifact, "path_switch_pending", note=reason,
                    trigger_id=trigger_id)
    return {"result": "switch_required", "reason": reason,
            "trigger_id": trigger_id, "pending_switch": pending}


def _path_switch_error(artifact):
    path_state = _as_path_state(artifact)
    pending = path_state.get("pending_switch") or {}
    return _error(
        CODE_PATH_SWITCH_REQUIRED,
        "当前路径已结束（旧路径 record 被拒）：按 switch_menu 用 "
        "goal-bridge --action path-switch --path-id … --switch-type … "
        "--idea … --stagnation-evidence \"… trigger_id={0}\" 登记新路径；"
        "不要停下等用户".format(pending.get("trigger_id", "")),
        switch_menu=list(SWITCH_MENU),
        trigger_id=pending.get("trigger_id"),
        path_budget=_path_budget_summary(artifact),
        artifact_revision=int(artifact.get("revision", 0)),
        current_path_id=path_state.get("current_path_id"),
    )


def _goal_parked_error(artifact):
    path_state = _as_path_state(artifact)
    handoff = path_state.get("handoff") or {}
    return _error(
        CODE_GOAL_PARKED,
        "目标停放（PARKED）：交接见 handoff；用用户新信息或新证据经 "
        "--action path-switch 登记新路径恢复（无需 --authorized-by），"
        "或用户 --action ruling --decision abort；会话继续其他工作",
        handoff=handoff,
        artifact_revision=int(artifact.get("revision", 0)),
        current_path_id=path_state.get("current_path_id"),
    )


def _reopen_current_path_window(artifact) -> None:
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    used = _usage_values(artifact)
    config = _effective_budget_config(artifact)
    for dimension in _BUDGET_LINE_DIMENSIONS:
        path["path_start_usage"][dimension] = used.get(dimension, 0.0)
        path["budget_allowance"][dimension] = (
            _budget_allowance(config[dimension]) if dimension in config else 0.0)
        path["budget_lines"][dimension] = (
            path["path_start_usage"][dimension] + path["budget_allowance"][dimension])
        path["budget_triggered"][dimension] = False
    path["ended_reason"] = None
    path["ended_at"] = None
    path["reopened_at"] = _now_iso()
    path_state["path_has_accepted"] = False
    path_state["consecutive_empty_paths"] = 0
    path_state["empty_segment_path_ids"] = [path["path_id"]]
    watermark = artifact.get("progress_watermark")
    if isinstance(watermark, dict):
        watermark["no_result_streak"] = 0


def _cancel_switch_by_progress(artifact, progress) -> None:
    path_state = _as_path_state(artifact)
    _record_accepted(artifact, path_state)
    path_state["switch_pending"] = False
    path_state["pending_switch"] = None
    path = _current_path(path_state)
    path["ended_reason"] = None
    path["ended_at"] = None
    path["reopened_at"] = _now_iso()
    _transition(artifact, "switch_cancelled_by_progress",
                note="accepted result after trigger")
    artifact["revision"] = int(artifact.get("revision", 0)) + 1
    path_state["last_recovery_revision"] = artifact["revision"]
    if progress["accepted_new"]:
        _advance_watermark(artifact, progress, None, 0)
    else:
        watermark = artifact.get("progress_watermark")
        if isinstance(watermark, dict):
            watermark["units"] = progress["snapshot"]
            watermark["delivery_pass"] = progress["delivery_pass"]


def _resume_from_park(artifact, progress) -> None:
    path_state = _as_path_state(artifact)
    _record_accepted(artifact, path_state)
    path_state["parked"] = False
    handoff = path_state.get("handoff")
    if handoff is not None:
        path_state.setdefault("handoff_history", []).append(handoff)
    path_state["handoff"] = None
    path = _current_path(path_state)
    path["ended_reason"] = None
    path["ended_at"] = None
    path["reopened_at"] = _now_iso()
    _transition(artifact, "progress_resume",
                note="accepted result while parked")
    artifact["revision"] = int(artifact.get("revision", 0)) + 1
    path_state["last_recovery_revision"] = artifact["revision"]
    if progress["accepted_new"]:
        _advance_watermark(artifact, progress, None, 0)
    else:
        watermark = artifact.get("progress_watermark")
        if isinstance(watermark, dict):
            watermark["units"] = progress["snapshot"]
            watermark["delivery_pass"] = progress["delivery_pass"]


# ── ①/②/④ the gate: record execution ─────────────────────────────────────


def _rules_version_disclosure(artifact) -> bool:
    """P2-2 (review R0): loud rules-version comparison on EVERY mutating
    path (record included, not just rulings).  A mismatch appends a
    ``rules_version_changed`` history row and re-pins the stored version
    — disclosure, never blocking (DEC-330: rules changes take effect via
    checkpoint + a NEW session, and a mixed version can never pass
    silently).  Returns True when a disclosure row was added."""
    current = _default_rules_version()
    if current == artifact["rules_version"]:
        return False
    artifact["transition_history"].append({
        "from": artifact["state"], "to": artifact["state"],
        "trigger": "rules_version_changed", "at": _now_iso(),
        "note": "{0} -> {1} (loud disclosure — mid-session hot upgrade "
                "stays forbidden, DEC-330; rules changes take effect "
                "via checkpoint + a NEW session)".format(
                    artifact["rules_version"], current),
        "rules_version_changed": True,
    })
    artifact["rules_version"] = current
    return True


def record_execution(goal_id, *, rounds=None, tokens=None, seconds=None,
                     cost=None, in_flight=False, task_ref="", governance_dir,
                     state_dir=None, config=None, usage_source="manual",
                     timeout_seconds=10.0) -> dict:
    """Record one execution attempt + fresh usage measurements.

    Budget lines are per path; accepted results only remind, no-result
    lines and stagnation end the path and require a ``path-switch``; a
    third empty path (or an exhausted segment menu) parks the goal.
    """
    if bridge_disabled():
        return {"goal_id": str(goal_id or ""), "allowed": True,
                "gate_disabled": True,
                "note": "goal bridge disabled ({0}) — legacy harness "
                        "goal behavior".format(DISABLE_ENV_VAR)}
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _record_execution_locked(
                goal, path, rounds=rounds, tokens=tokens,
                seconds=seconds, cost=cost, in_flight=in_flight,
                task_ref=task_ref, governance_dir=governance_dir,
                config=config, usage_source=usage_source)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_execution_locked(goal, path, *, rounds, tokens, seconds,
                             cost, in_flight, task_ref, governance_dir,
                             config, usage_source="manual", artifact=None,
                             progress=None, include_acceptance=False):
    """The record body — caller holds the artifact target lock."""
    if artifact is None:
        artifact, err = _load_artifact(path, goal, config or DEFAULT_BUDGET_CONFIG)
        if err is not None:
            return err
    _rules_version_disclosure(artifact)
    bound = "intent_sha256" in artifact
    path_state = _as_path_state(artifact)

    def refusal_row(kind):
        path_state.setdefault("refusal_history", []).append({
            "kind": kind, "state": artifact["state"], "at": _now_iso(),
        })
        path_state["refusals"] = int(path_state.get("refusals", 0) or 0) + 1

    def refuse_state(code, kind):
        artifact["unauthorized_attempts"].append({
            "kind": kind, "state": artifact["state"],
            "at": _now_iso(), "in_flight": bool(in_flight),
        })
        _save(path, artifact)
        detail = {
            CODE_DRAINING: "旧记录收口中（DRAINING）：不再等用户范围裁决；"
                           "请用 goal-bridge --action path-switch 登记新路径"
                           "恢复 RUNNING（无需 --authorized-by；BLOCKED 仍须"
                           "用户授权）",
            CODE_SCOPE_RULING_REQUIRED:
                "旧记录已收口（CHECKPOINTED）：不再向用户发范围裁决；"
                "请用 goal-bridge --action path-switch 登记新路径恢复 "
                "RUNNING（无需 --authorized-by）；用户主动叫停走 "
                "--action ruling --decision abort",
            CODE_BLOCKED: "目标已 BLOCKED：未授权续跑被拒并已留痕——"
                          "仅用户主动裁决可恢复（goal-bridge --action "
                          "ruling --decision … --authorized-by <用户>）",
        }[code]
        return _error(code, detail)

    # Outcome arrival / parked / switch-pending checks come FIRST (2.1 第 1 条).
    accepted_already = False
    accepted_reason = None
    if bound and artifact["state"] in ("RUNNING", "PARKED"):
        if progress is None:
            progress = _progress_snapshot(artifact, goal, governance_dir)
        if artifact["state"] == "PARKED":
            handoff = path_state.get("handoff") or {}
            if _accepted_after_marker(progress, handoff.get("accepted_at_park")):
                _resume_from_park(artifact, progress)
                accepted_already = True
                accepted_reason = "accepted_after_park"
            else:
                refusal_row("execution")
                _save(path, artifact)
                return _goal_parked_error(artifact)
        elif path_state.get("switch_pending"):
            pending = path_state.get("pending_switch") or {}
            if _accepted_after_marker(progress, pending.get("accepted_at_trigger")):
                _cancel_switch_by_progress(artifact, progress)
                accepted_already = True
                accepted_reason = "accepted_after_trigger"
            else:
                refusal_row("execution")
                _save(path, artifact)
                return _path_switch_error(artifact)
    state = artifact["state"]
    if state == "DRAINING" and not in_flight:
        return refuse_state(CODE_DRAINING, "execution")
    if state == "CHECKPOINTED":
        return refuse_state(CODE_SCOPE_RULING_REQUIRED, "execution")
    if state == "BLOCKED":
        return refuse_state(CODE_BLOCKED, "execution")

    # Merge measurements into the persisted usage (max lower bound).
    measurements = {"rounds": rounds, "tokens": tokens,
                    "wall_clock": seconds, "cost": cost}
    if bound:
        try:
            used = _bound_usage(artifact)
            for dimension, value in measurements.items():
                if value is not None:
                    if dimension not in artifact["budget_config"]:
                        raise ValueError(f"budget dimension is not configured: {dimension}")
                    measure = _budget_number(
                        value, dimension,
                        integral=DIMENSION_FIELDS[dimension][1] is int)
                    used[dimension] = max(used.get(dimension, 0), measure)
            if not used:
                raise ValueError("bound goal has no budget measurements; record current usage first")
            effective = _effective_budget_config(artifact)
            judged = _judge_bound_usage(used, effective)
            usage_updated = {
                dimension: (max(_usage_values(artifact).get(dimension, 0), value)
                            if value is not None else None)
                for dimension, value in measurements.items()
            }
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
    else:
        judged = judge_budget(rounds=rounds, tokens=tokens,
                              seconds=seconds, cost=cost,
                              config=artifact["budget_config"])
        used = {}
        usage_updated = measurements

    if bound and in_flight and task_ref and task_ref != artifact["task_ref"]:
        return _error(CODE_SCHEMA_VIOLATION, "in-flight task reference differs from the accepted task")
    if bound and state == "RUNNING":
        try:
            if _current_contract_sha256(governance_dir, goal) != artifact["contract_sha256"]:
                raise ValueError("contract changed; bind an explicitly new goal")
        except (OSError, ValueError) as exc:
            return _error(CODE_SCHEMA_VIOLATION, f"cannot start work for bound goal: {exc}")

    artifact["budget_consumption"] = judged["zones"]
    if usage_source and bound:
        sources = artifact.setdefault("usage_source", {})
        for dimension in judged["zones"]:
            sources[dimension] = usage_source
    if bound and task_ref and not in_flight:
        artifact["task_ref"] = task_ref

    path_state = _as_path_state(artifact)
    current_rounds = used.get("rounds") if bound else rounds
    if state == "RUNNING":
        if not bound:
            progress = {"snapshot": {}, "delivery_pass": False,
                        "visible": False, "accepted_new": False,
                        "accepted_evidence": False, "gate_event": False,
                        "active_review": False}
        watermark = artifact.get("progress_watermark")
        baseline = not isinstance(watermark, dict)
        if baseline:
            _baseline_watermark(artifact, progress if bound else
                                {"snapshot": {}, "delivery_pass": False}, current_rounds)
            if bound and progress["accepted_evidence"]:
                _record_accepted(artifact, path_state)
                accepted_already = True
                accepted_reason = "accepted"
            round_delta = 0
            status = "baseline"
        else:
            progress = progress if bound else None
            if progress is None:
                progress = {"snapshot": {}, "delivery_pass": False,
                            "visible": False, "accepted_new": False,
                            "accepted_evidence": False, "gate_event": False,
                            "active_review": False}
            round_delta = _round_delta(artifact, progress, current_rounds, usage_updated)
            if progress["accepted_new"] and not accepted_already:
                _record_accepted(artifact, path_state)
                accepted_already = True
                accepted_reason = "accepted"
            _advance_watermark(artifact, progress, current_rounds, round_delta)
            current = _current_path(path_state)
            current["work_rounds"] = int(current.get("work_rounds", 0)) + round_delta
            if accepted_already:
                status = "progressed"
            elif progress["gate_event"] or progress["active_review"]:
                status = "gate_event"
            elif round_delta > 0:
                status = "no_progress"
            else:
                status = "unchanged"

        current = _current_path(path_state)
        config_effective = _effective_budget_config(artifact)
        triggered_now = []
        advisory = []
        for dimension in _BUDGET_LINE_DIMENSIONS:
            if dimension not in config_effective:
                continue
            line = float(current["budget_lines"].get(dimension, 0.0))
            value = _usage_values(artifact).get(dimension)
            if value is not None and value >= line:
                advisory.append(dimension)
                if not current["budget_triggered"].get(dimension):
                    current["budget_triggered"][dimension] = True
                    triggered_now.append(dimension)

        if accepted_already:
            review = {"result": "continue", "reason": accepted_reason,
                      "trigger_id": None}
        elif not (bound and progress.get("visible")):
            review = {"result": "continue",
                      "reason": ("progress_unavailable_reminder_only"
                                 if triggered_now else "ok"),
                      "trigger_id": None}
        elif triggered_now:
            if path_state.get("path_has_accepted"):
                review = {"result": "continue",
                          "reason": "budget_line_with_progress",
                          "trigger_id": None}
            else:
                review = _path_trigger(
                    artifact, "budget_line_no_result:" + ",".join(sorted(triggered_now)),
                    advisory, progress=progress)
        elif int((artifact.get("progress_watermark") or {}).get("no_result_streak", 0) or 0) \
                >= PATH_STAGNATION_ROUNDS:
            review = _path_trigger(artifact, "stagnation", advisory, progress=progress)
        else:
            review = {"result": "continue", "reason": "ok", "trigger_id": None}

        artifact_snapshot = {
            "goal_id": goal, "allowed": True, "state": artifact["state"],
            "zones": judged["zones"], "progress": {
                "status": status,
                "visible": bool(progress.get("visible")),
                "rounds_delta": round_delta,
            },
            "path_review": {
                **review,
                "menu": list(SWITCH_MENU),
                "advisory_dimensions": advisory,
                "path_budget": _path_budget_summary(artifact),
            },
            "path_budget": _path_budget_summary(artifact),
            "path_state": _progress_summary(artifact),
            "progress_summary": _progress_summary(artifact),
            "artifact_revision": int(artifact.get("revision", 0)),
            "current_path_id": path_state.get("current_path_id"),
            "disclosures": _source_disclosures(artifact),
        }
        if include_acceptance:
            artifact_snapshot["_acceptance"] = progress.get("delivery_verdict")
        artifact_snapshot["path_review"]["disclosures"] = list(
            artifact_snapshot["disclosures"])
        if triggered_now:
            artifact_snapshot["disclosures"].append("BUDGET_LINE_TRIGGERED")
        if review["result"] == "switch_required":
            artifact_snapshot["switch_menu"] = list(SWITCH_MENU)
            artifact_snapshot["trigger_id"] = review.get("trigger_id")
        if review["result"] == "parked":
            artifact_snapshot["parked"] = True
            artifact_snapshot["handoff"] = review.get("handoff")
        if baseline and artifact_snapshot["path_review"]["reason"] == "ok":
            artifact_snapshot["path_review"]["reason"] = "baseline"
        _save(path, artifact)
        # Re-project status keys after the save (state may have become PARKED).
        artifact_snapshot["state"] = artifact["state"]
        artifact_snapshot["path_state"] = _progress_summary(artifact)
        artifact_snapshot["progress_summary"] = _progress_summary(artifact)
        artifact_snapshot["current_path_id"] = _as_path_state(artifact).get("current_path_id")
        artifact_snapshot["path_budget"] = _path_budget_summary(artifact)
        artifact_snapshot["path_review"]["path_budget"] = _path_budget_summary(artifact)
        return artifact_snapshot

    # Legacy DRAINING in-flight continuation: record usage, stay DRAINING.
    _save(path, artifact)
    return {"goal_id": goal, "allowed": True, "state": artifact["state"],
            "zones": judged["zones"],
            "path_review": {"result": "continue", "reason": "legacy_in_flight",
                            "menu": list(SWITCH_MENU), "trigger_id": None,
                            "advisory_dimensions": [],
                            "path_budget": _path_budget_summary(artifact)},
            "path_budget": _path_budget_summary(artifact),
            "progress_summary": _progress_summary(artifact),
            "artifact_revision": int(artifact.get("revision", 0)),
            "current_path_id": _as_path_state(artifact).get("current_path_id")}


# ── ③ checkpoint ───────────────────────────────────────────────────────────


def write_checkpoint(goal_id, *, task_ref="", obligations=None,
                     governance_dir, state_dir=None, config=None,
                     rules_version=None, timeout_seconds=10.0) -> dict:
    """Refresh the checkpoint faces without leaving RUNNING (FIX-688)."""
    if bridge_disabled():
        return _write_checkpoint_legacy(
            goal_id, task_ref=task_ref, obligations=obligations,
            governance_dir=governance_dir, state_dir=state_dir,
            config=config, rules_version=rules_version,
            timeout_seconds=timeout_seconds)
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _write_checkpoint_locked(
                goal, path, task_ref=task_ref, obligations=obligations,
                governance_dir=governance_dir, config=config,
                rules_version=rules_version)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _write_checkpoint_locked(goal, path, *, task_ref, obligations,
                             governance_dir, config, rules_version, artifact=None):
    """The checkpoint body — caller holds the artifact lock."""
    if artifact is None:
        artifact, err = _load_artifact(path, goal, config or DEFAULT_BUDGET_CONFIG)
        if err is not None:
            return err
    already = artifact["state"] == "CHECKPOINTED"
    bound = "intent_sha256" in artifact
    retry = (bound and artifact["state"] in ("CHECKPOINTED", "BLOCKED")
             and artifact["checkpoint_materialized"])
    if bound:
        try:
            if obligations is not None:
                obligations = list(obligations)
                _validate_obligations(obligations)
        except (TypeError, ValueError) as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        if retry and ((task_ref and task_ref != artifact["task_ref"])
                      or (obligations is not None and obligations != artifact["obligations"])):
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "checkpoint already saved with different task or obligations; "
                          "obtain an authorized resume before creating a new checkpoint")
    if not retry:
        if task_ref:
            artifact["task_ref"] = str(task_ref)
        if obligations is not None:
            artifact["obligations"] = list(obligations)
        artifact["ledger"] = _ledger_summary(governance_dir)
        if rules_version:
            artifact["rules_version"] = str(rules_version)
        if bound:
            artifact["checkpoint_materialized"] = artifact["state"] in ("CHECKPOINTED", "BLOCKED")
        _save(path, artifact)
    return {
        "goal_id": goal,
        "state": artifact["state"],
        "revision": artifact["revision"],
        "artifact_path": str(path),
        "budget_consumption": artifact["budget_consumption"],
        "path_budget": _path_budget_summary(artifact),
        "progress_summary": _progress_summary(artifact),
        "path_state": _as_path_state(artifact),
    }


# ── ④ ruling / resume authorization + path actions ───────────────────────


def _write_checkpoint_legacy(goal_id, *, task_ref="", obligations=None,
                             governance_dir, state_dir=None, config=None,
                             rules_version=None, timeout_seconds=10.0) -> dict:
    """v0.103.3 checkpoint behavior used only by ``GOVERNANCE_GOAL_BRIDGE=off``."""
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _write_checkpoint_locked_legacy(
                goal, path, task_ref=task_ref, obligations=obligations,
                governance_dir=governance_dir, config=config,
                rules_version=rules_version)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _write_checkpoint_locked_legacy(goal, path, *, task_ref, obligations,
                                    governance_dir, config, rules_version,
                                    artifact=None):
    if artifact is None:
        artifact, err = _load_artifact(path, goal, config or DEFAULT_BUDGET_CONFIG)
        if err is not None:
            return err
    already = artifact["state"] == "CHECKPOINTED"
    bound = "intent_sha256" in artifact
    retry = (bound and artifact["state"] in ("CHECKPOINTED", "BLOCKED")
             and artifact["checkpoint_materialized"])
    if bound:
        try:
            if obligations is not None:
                obligations = list(obligations)
                _validate_obligations(obligations)
        except (TypeError, ValueError) as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        if retry and ((task_ref and task_ref != artifact["task_ref"])
                      or (obligations is not None and obligations != artifact["obligations"])):
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "checkpoint already saved with different task or obligations; "
                          "obtain an authorized resume before creating a new checkpoint")
    if not retry:
        if task_ref:
            artifact["task_ref"] = str(task_ref)
        if obligations is not None:
            artifact["obligations"] = list(obligations)
        artifact["ledger"] = _ledger_summary(governance_dir)
        if rules_version:
            artifact["rules_version"] = str(rules_version)
        if artifact["state"] == "RUNNING":
            _transition(artifact, "danger_zone", note="explicit checkpoint")
        if artifact["state"] == "DRAINING":
            _transition(artifact, "drained", note="explicit checkpoint")
        if bound or (artifact["state"] == "CHECKPOINTED" and not already):
            artifact["revision"] = int(artifact.get("revision", 0)) + 1
        if bound:
            artifact["checkpoint_materialized"] = True
        _save(path, artifact)
    return {
        "goal_id": goal,
        "state": artifact["state"],
        "revision": artifact["revision"],
        "artifact_path": str(path),
        "scope_ruling_options": list(_LEGACY_SCOPE_RULING_OPTIONS),
        "ask_contract": _LEGACY_ASK_CONTRACT,
        "budget_consumption": artifact["budget_consumption"],
    }


def _apply_new_limits_legacy(artifact, new_limits):
    if not new_limits:
        return
    config = artifact["budget_config"]
    bound = "intent_sha256" in artifact
    if bound:
        if not isinstance(new_limits, dict) or new_limits.keys() - config.keys():
            raise ValueError("new budget limits must name configured dimensions")
        for dimension, limit in new_limits.items():
            _budget_number(limit, dimension,
                           integral=DIMENSION_FIELDS[dimension][1] is int, positive=True)
    for dimension, limit in new_limits.items():
        if dimension in config:
            config[dimension]["limit"] = limit
    if bound:
        _validate_bound_artifact(artifact)
        artifact["budget_consumption"] = _judge_bound_usage(
            _bound_usage(artifact), config)["zones"]


def _record_scope_ruling(artifact, decision, authorized_by, new_limits):
    ruling = {
        "decision": decision,
        "authorized_by": str(authorized_by or ""),
        "decided_at": _now_iso(),
        "new_limits": dict(_normalized_limits(new_limits or {})),
    }
    artifact["scope_ruling"] = ruling
    artifact.setdefault("scope_ruling_history", []).append(dict(ruling))


def _apply_new_limits(artifact, new_limits):
    if not new_limits:
        return
    new_limits = _normalized_limits(new_limits)
    config = artifact["budget_config"]
    bound = "intent_sha256" in artifact
    if bound:
        if not isinstance(new_limits, dict) or new_limits.keys() - config.keys():
            raise ValueError("new budget limits must name configured dimensions")
        for dimension, limit in new_limits.items():
            _budget_number(limit, dimension,
                           integral=DIMENSION_FIELDS[dimension][1] is int, positive=True)
    for dimension, limit in new_limits.items():
        if dimension in config:
            config[dimension]["limit"] = limit
            config[dimension]["source"] = "user"
            config[dimension]["danger_ratio"] = 1.0
            if float(config[dimension].get("warn_ratio", 0.6)) >= 1.0:
                config[dimension]["warn_ratio"] = 0.6
    if bound:
        _validate_bound_artifact(artifact)
        effective = _effective_budget_config(artifact)
        artifact["budget_consumption"] = _judge_bound_usage(
            _bound_usage(artifact), effective)["zones"]
        _refresh_path_budget(artifact)


def record_ruling(goal_id, *, decision, authorized_by="",
                  new_limits=None, governance_dir, state_dir=None,
                  rules_version=None, timeout_seconds=10.0) -> dict:
    """Record a user override: abort, or an explicitly authorized resume."""
    if bridge_disabled():
        return _record_ruling_legacy(
            goal_id, decision=decision, authorized_by=authorized_by,
            new_limits=new_limits, governance_dir=governance_dir,
            state_dir=state_dir, rules_version=rules_version,
            timeout_seconds=timeout_seconds)
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    decision = str(decision or "").strip()
    if decision not in RULING_DECISIONS:
        return _error(CODE_SCHEMA_VIOLATION,
                      "decision must be one of {0} (got {1!r})"
                      .format(list(RULING_DECISIONS), decision))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _record_ruling_locked(
                goal, path, decision=decision,
                authorized_by=authorized_by, new_limits=new_limits,
                rules_version=rules_version)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_ruling_locked(goal, path, *, decision, authorized_by,
                          new_limits, rules_version):
    artifact, err = _load_artifact(path, goal, None)
    if err is not None:
        return err

    rules_changed = False
    if rules_version and str(rules_version) != artifact["rules_version"]:
        rules_changed = True

    state = artifact["state"]
    path_state = _as_path_state(artifact)
    if (decision != "abort"
            and artifact.get("tree_stop", {}).get("status") == "PENDING"):
        return _error(CODE_TREE_TAIL_PENDING,
                      "DSH 树尾部尚未结算：先由宿主自动 tree-settle 完成尾部，再登记 path-switch")
    if "intent_sha256" in artifact and decision == "reduce-scope" and str(authorized_by or "").strip():
        return _error(CODE_SCHEMA_VIOLATION, "bound intent cannot change; bind an explicitly new goal")

    if decision == "abort":
        if state not in ("RUNNING", "DRAINING", "CHECKPOINTED", "PARKED"):
            return _error(CODE_ILLEGAL_TRANSITION,
                          "goal {0!r} is {1} — abort applies to RUNNING/DRAINING/"
                          "CHECKPOINTED/PARKED".format(goal, state))
        _record_scope_ruling(artifact, decision, authorized_by, {})
        _transition(artifact, "block_decision", note="user ruling: abort")
        if rules_changed:
            _append_history(
                artifact, "rules_version_changed",
                note="{0} -> {1} (loud disclosure — mid-session hot "
                     "upgrade stays forbidden, DEC-330)".format(
                         artifact["rules_version"], rules_version),
                rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        _save(path, artifact)
        return {"goal_id": goal, "state": artifact["state"],
                "decision": decision, "rules_version_changed": rules_changed,
                "revision": artifact["revision"],
                "progress_summary": _progress_summary(artifact)}

    resume_direction = decision in ("continue", "extend-budget")
    if state == "RUNNING" and path_state.get("switch_pending") and resume_direction:
        if not str(authorized_by or "").strip():
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": state, "at": _now_iso(),
                "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "当前路径待换：优先 goal-bridge --action path-switch；仅用户"
                "主动继续原路径需 --authorized-by <用户>（未授权尝试已留痕）")
        try:
            _apply_new_limits(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        _record_scope_ruling(artifact, decision, authorized_by, new_limits)
        _transition(artifact, "authorized_resume",
                    note="user ruling: {0} by {1}".format(decision, authorized_by))
        path_state["switch_pending"] = False
        path_state["pending_switch"] = None
        _reopen_current_path_window(artifact)
        artifact["revision"] = int(artifact.get("revision", 0)) + 1
        path_state["last_recovery_revision"] = artifact["revision"]
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure — mid-session hot "
                                 "upgrade stays forbidden, DEC-330)".format(
                                     artifact["rules_version"], rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        _save(path, artifact)
        return {"goal_id": goal, "state": artifact["state"],
                "decision": decision, "rules_version_changed": rules_changed,
                "revision": artifact["revision"],
                "progress_summary": _progress_summary(artifact)}

    if state == "PARKED" and resume_direction:
        if not str(authorized_by or "").strip():
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": state, "at": _now_iso(),
                "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "目标停放（PARKED）恢复需用户授权；优先 --action path-switch，"
                "仅用户主动继续原路径需 --authorized-by <用户>（未授权尝试已留痕）")
        try:
            _apply_new_limits(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        _record_scope_ruling(artifact, decision, authorized_by, new_limits)
        _transition(artifact, "authorized_resume",
                    note="user ruling: {0} by {1}".format(decision, authorized_by))
        path_state["parked"] = False
        handoff = path_state.get("handoff")
        if handoff is not None:
            path_state.setdefault("handoff_history", []).append(handoff)
        path_state["handoff"] = None
        _reopen_current_path_window(artifact)
        artifact["revision"] = int(artifact.get("revision", 0)) + 1
        path_state["last_recovery_revision"] = artifact["revision"]
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        _save(path, artifact)
        return {"goal_id": goal, "state": artifact["state"],
                "decision": decision, "rules_version_changed": rules_changed,
                "revision": artifact["revision"],
                "progress_summary": _progress_summary(artifact)}

    if state == "CHECKPOINTED":
        if (decision != "abort"
                and not str(authorized_by or "").strip()):
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": "CHECKPOINTED",
                "at": _now_iso(), "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "旧记录 CHECKPOINTED 不再等用户范围裁决：请用 goal-bridge "
                "--action path-switch 登记新路径恢复 RUNNING（无需 "
                "--authorized-by）；仅用户主动覆盖时用 --action ruling "
                "--decision {0} --authorized-by <用户>（未授权尝试已留痕）"
                .format(decision))
        if ("intent_sha256" in artifact and decision != "abort"
                and not artifact["checkpoint_materialized"]):
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "materialize the current checkpoint before resuming the goal")
        try:
            _apply_new_limits(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        _record_scope_ruling(artifact, decision, authorized_by, new_limits)
        _transition(artifact, "scope_ruling",
                    note="user ruling: {0}".format(decision))
        artifact["revision"] = int(artifact.get("revision", 0)) + 1
        path_state["last_recovery_revision"] = artifact["revision"]
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure)".format(
                                artifact["rules_version"], rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        _save(path, artifact)
        return {"goal_id": goal, "state": artifact["state"],
                "decision": decision, "rules_version_changed": rules_changed,
                "revision": artifact["revision"],
                "progress_summary": _progress_summary(artifact)}

    if state == "BLOCKED":
        if (decision not in AUTHORIZED_DECISIONS
                or not str(authorized_by or "").strip()):
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": "BLOCKED",
                "at": _now_iso(), "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "BLOCKED 目标的续跑未获用户授权——decision={0!r} "
                "authorized_by={1!r}；合法路径：仅用户经 --action ruling "
                "--decision reduce-scope/extend-budget/continue "
                "--authorized-by <用户> 授权恢复（未授权尝试已留痕；"
                "不要用 path-switch 绕过）".format(decision, authorized_by))
        if "intent_sha256" in artifact and not artifact["checkpoint_materialized"]:
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "materialize the current checkpoint before resuming the goal")
        try:
            _apply_new_limits(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        _record_scope_ruling(artifact, decision, authorized_by, new_limits)
        _transition(artifact, "authorized_resume",
                    note="user ruling: {0} by {1}".format(decision, authorized_by))
        path_state["switch_pending"] = False
        path_state["pending_switch"] = None
        path_state["parked"] = False
        handoff = path_state.get("handoff")
        if handoff is not None:
            path_state.setdefault("handoff_history", []).append(handoff)
        path_state["handoff"] = None
        _reopen_current_path_window(artifact)
        artifact["revision"] = int(artifact.get("revision", 0)) + 1
        path_state["last_recovery_revision"] = artifact["revision"]
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        _save(path, artifact)
        return {"goal_id": goal, "state": "RUNNING",
                "decision": decision, "rules_version_changed": rules_changed,
                "revision": artifact["revision"],
                "progress_summary": _progress_summary(artifact)}

    if state == "RUNNING":
        return _error(
            CODE_ILLEGAL_TRANSITION,
            "goal {0!r} is RUNNING (not switch_pending) — a resume ruling "
            "does not apply; use --action path-switch for path changes".format(goal))
    if state == "DRAINING":
        return _error(
            CODE_ILLEGAL_TRANSITION,
            "goal {0!r} is legacy DRAINING — use --action path-switch to "
            "recover RUNNING (abort remains available)".format(goal))
    return _error(
        CODE_ILLEGAL_TRANSITION,
        "goal {0!r} is {1} — a ruling applies to PARKED/CHECKPOINTED "
        "(resume) or BLOCKED (authorized resume)".format(goal, state))


def _record_ruling_legacy(goal_id, *, decision, authorized_by="",
                          new_limits=None, governance_dir, state_dir=None,
                          rules_version=None, timeout_seconds=10.0) -> dict:
    """v0.103.3 ruling behavior used only by ``GOVERNANCE_GOAL_BRIDGE=off``."""
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    decision = str(decision or "").strip()
    if decision not in RULING_DECISIONS:
        return _error(CODE_SCHEMA_VIOLATION,
                      "decision must be one of {0} (got {1!r})"
                      .format(list(RULING_DECISIONS), decision))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _record_ruling_locked_legacy(
                goal, path, decision=decision,
                authorized_by=authorized_by, new_limits=new_limits,
                rules_version=rules_version)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_ruling_locked_legacy(goal, path, *, decision, authorized_by,
                                 new_limits, rules_version):
    artifact, err = _load_artifact(path, goal, None)
    if err is not None:
        return err

    rules_changed = False
    if rules_version and str(rules_version) != artifact["rules_version"]:
        rules_changed = True

    state = artifact["state"]
    if decision != "abort" and artifact.get("tree_stop", {}).get("status") == "PENDING":
        return _error(CODE_SCOPE_RULING_REQUIRED,
                      "finish recording the stopped DSH goal tree's settled tail")
    if ("intent_sha256" in artifact and decision == "reduce-scope"
            and str(authorized_by or "").strip()):
        return _error(CODE_SCHEMA_VIOLATION,
                      "bound intent cannot change; bind an explicitly new goal")

    if state == "CHECKPOINTED":
        if (decision != "abort" and not str(authorized_by or "").strip()):
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": "CHECKPOINTED",
                "at": _now_iso(), "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "CHECKPOINTED 恢复方向裁决（{0}）未获授权——authorized_by "
                "为空；范围裁决 MUST 经用户（AskUserQuestion 呈现四选项后"
                "带 --authorized-by 记录——禁静默续跑，与 BLOCKED 面对称；"
                "未授权尝试已留痕）".format(decision))
        if ("intent_sha256" in artifact and decision != "abort"
                and not artifact["checkpoint_materialized"]):
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "materialize the current checkpoint before resuming the goal")
        try:
            _apply_new_limits_legacy(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        artifact["scope_ruling"] = {
            "decision": decision,
            "authorized_by": str(authorized_by or ""),
            "decided_at": _now_iso(),
            "new_limits": dict(new_limits or {}),
        }
        if decision == "abort":
            _transition(artifact, "block_decision", note="user ruling: abort")
        else:
            _transition(artifact, "scope_ruling",
                        note="user ruling: {0}".format(decision))
            artifact["revision"] = int(artifact.get("revision", 0)) + 1
            if "intent_sha256" in artifact:
                artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(
                artifact, "rules_version_changed",
                note="{0} -> {1} (loud disclosure — mid-session hot "
                     "upgrade stays forbidden, DEC-330)".format(
                         artifact["rules_version"], rules_version),
                rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        _save(path, artifact)
        return {"goal_id": goal, "state": artifact["state"],
                "decision": decision,
                "rules_version_changed": rules_changed,
                "revision": artifact["revision"]}

    if state == "BLOCKED":
        if (decision not in AUTHORIZED_DECISIONS
                or not str(authorized_by or "").strip()):
            artifact["unauthorized_attempts"].append({
                "kind": "resume", "state": "BLOCKED",
                "at": _now_iso(), "decision": decision,
            })
            _save(path, artifact)
            return _error(
                CODE_UNAUTHORIZED_RESUME,
                "BLOCKED 目标的续跑未获授权——decision={0!r} "
                "authorized_by={1!r}；合法路径：--decision "
                "reduce-scope/extend-budget --authorized-by <用户> "
                "（未授权尝试已留痕）".format(decision, authorized_by))
        if "intent_sha256" in artifact and not artifact["checkpoint_materialized"]:
            return _error(CODE_SCOPE_RULING_REQUIRED,
                          "materialize the current checkpoint before resuming the goal")
        try:
            _apply_new_limits_legacy(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        artifact["scope_ruling"] = {
            "decision": decision,
            "authorized_by": str(authorized_by),
            "decided_at": _now_iso(),
            "new_limits": dict(new_limits or {}),
        }
        _transition(artifact, "authorized_resume",
                    note="user ruling: {0} by {1}".format(decision, authorized_by))
        artifact["revision"] = int(artifact.get("revision", 0)) + 1
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure)".format(
                                artifact["rules_version"], rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        _save(path, artifact)
        return {"goal_id": goal, "state": "RUNNING",
                "decision": decision,
                "rules_version_changed": rules_changed,
                "revision": artifact["revision"]}

    return _error(
        CODE_ILLEGAL_TRANSITION,
        "goal {0!r} is {1} — a ruling applies to CHECKPOINTED (scope "
        "ruling) or BLOCKED (authorized resume) states only".format(
            goal, state))


def _normalized_idea(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _legacy_recovery_token(artifact) -> str:
    return "recovery:{0}:{1}:{2}".format(
        artifact["state"], artifact["goal_id"], artifact.get("revision", 0))


def record_path_switch(goal_id, *, path_id, switch_type, idea,
                       stagnation_evidence, governance_dir, state_dir=None,
                       timeout_seconds=10.0) -> dict:
    """Register a new tried path after a trigger / legacy recovery."""
    if bridge_disabled():
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal bridge is disabled; path registration is unavailable",
                      gate_disabled=True)
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION, f"invalid goal_id: {goal_id!r}")
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            return _record_path_switch_locked(
                goal, path, path_id=path_id, switch_type=switch_type,
                idea=idea, stagnation_evidence=stagnation_evidence,
                governance_dir=governance_dir)
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_path_switch_locked(goal, path, *, path_id, switch_type, idea,
                               stagnation_evidence, governance_dir):
    artifact, err = _load_artifact(path, goal, None)
    if err is not None:
        return err
    path_state = _as_path_state(artifact)
    state = artifact["state"]
    pending = path_state.get("pending_switch") or {}
    handoff = path_state.get("handoff") or {}
    switch_pending = bool(path_state.get("switch_pending"))
    legacy = state in ("DRAINING", "CHECKPOINTED")
    allowed = ((state == "RUNNING" and switch_pending)
               or state == "PARKED" or legacy)
    if not allowed:
        return _error(CODE_ILLEGAL_TRANSITION,
                      "path-switch applies to switch_pending RUNNING, PARKED, "
                      "or legacy DRAINING/CHECKPOINTED (state={0})".format(state))
    if artifact.get("tree_stop", {}).get("status") == "PENDING":
        return _error(
            CODE_TREE_TAIL_PENDING,
            "DSH 树尾部尚未结算：先由宿主自动 tree-settle 完成尾部，再登记 path-switch")
    path_id = str(path_id or "").strip()
    if not _PATH_ID_RE.fullmatch(path_id):
        return _error(CODE_SCHEMA_VIOLATION, "invalid path_id")
    if any(item.get("path_id") == path_id for item in path_state["paths"]):
        return _error(CODE_SCHEMA_VIOLATION, "path_id already exists in the goal's history")
    switch_type = str(switch_type or "").strip()
    if switch_type not in _SWITCH_IDS:
        return _error(CODE_SCHEMA_VIOLATION,
                      "switch_type must be one of {0}".format(list(_SWITCH_IDS)))
    segment = [item for item in path_state["paths"]
               if item.get("path_id") in path_state.get("empty_segment_path_ids", [])]
    if any(item.get("switch_type") == switch_type for item in segment):
        return _error(CODE_SCHEMA_VIOLATION,
                      "switch_type already tried in the current empty path segment")
    idea = str(idea or "").strip()
    if not idea:
        return _error(CODE_SCHEMA_VIOLATION, "idea must be nonempty text")
    normalized = _normalized_idea(idea)
    if any(_normalized_idea(item.get("idea")) == normalized
           for item in path_state["paths"]):
        return _error(CODE_SCHEMA_VIOLATION,
                      "idea repeats an already tried path (normalized comparison)")
    evidence = str(stagnation_evidence or "").strip()
    if not evidence:
        return _error(CODE_SCHEMA_VIOLATION, "stagnation_evidence must be nonempty text")
    if switch_pending:
        token = pending.get("trigger_id")
        trigger_reason = pending.get("reason") or "path_switch"
    elif state == "PARKED":
        token = handoff.get("trigger_id")
        trigger_reason = "parked_recovery"
    else:
        token = _legacy_recovery_token(artifact)
        trigger_reason = "legacy_recovery:{0}".format(state)
    if not token or "trigger_id={0}".format(token) not in evidence:
        return _error(CODE_SCHEMA_VIOLATION,
                      "stagnation_evidence must contain trigger_id={0}".format(token))

    current = _current_path(path_state)
    old_ids = [item["path_id"] for item in path_state["paths"]]
    if current.get("ended_at") is None:
        current["ended_at"] = _now_iso()
        current["ended_reason"] = trigger_reason
    current["stagnation_evidence"] = evidence
    if state == "PARKED":
        path_state["parked"] = False
        if handoff:
            path_state.setdefault("handoff_history", []).append(handoff)
        path_state["handoff"] = None
        path_state["consecutive_empty_paths"] = 0
        path_state["empty_segment_path_ids"] = []
    elif legacy:
        path_state["consecutive_empty_paths"] = 0
        path_state["empty_segment_path_ids"] = [current["path_id"]]
    used = _usage_values(artifact)
    machine = ("machine evidence: reason={0}; no_result_streak={1}; "
               "used={2}; trigger_id={3}").format(
                   trigger_reason,
                   (artifact.get("progress_watermark") or {}).get("no_result_streak", 0),
                   {dimension: used.get(dimension) for dimension in _BUDGET_LINE_DIMENSIONS},
                   token)
    record = _new_path_record(
        artifact, path_id=path_id, switch_type=switch_type, idea=idea,
        stagnation_evidence=evidence + "\n" + machine,
        attempted_paths=old_ids, trigger_reason=trigger_reason,
        trigger_id=token)
    path_state["paths"].append(record)
    path_state["current_path_id"] = path_id
    path_state["empty_segment_path_ids"] = list(
        path_state.get("empty_segment_path_ids", [])) + [path_id]
    path_state["switch_pending"] = False
    path_state["pending_switch"] = None
    path_state["path_has_accepted"] = False
    watermark = artifact.setdefault("progress_watermark", {})
    watermark["no_result_streak"] = 0
    _transition(artifact, "path_switch", note=trigger_reason)
    artifact["revision"] = int(artifact.get("revision", 0)) + 1
    path_state["last_recovery_revision"] = artifact["revision"]
    if "intent_sha256" in artifact:
        artifact["checkpoint_materialized"] = False
    _save(path, artifact)
    return {
        "goal_id": goal, "state": artifact["state"],
        "revision": artifact["revision"],
        "current_path_id": path_id,
        "path_state": path_state,
        "progress_summary": _progress_summary(artifact),
        "path_budget": _path_budget_summary(artifact),
        "progress_watermark": artifact.get("progress_watermark"),
    }


def record_handoff_note(goal_id, *, category, why_user, question,
                        governance_dir, state_dir=None,
                        timeout_seconds=10.0) -> dict:
    """Write the optional needs_user_decision block into a PARKED handoff."""
    if bridge_disabled():
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal bridge is disabled; handoff notes are unavailable",
                      gate_disabled=True)
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION, f"invalid goal_id: {goal_id!r}")
    category = str(category or "").strip()
    why_user = str(why_user or "").strip()
    question = str(question or "").strip()
    if (category not in _HANDOFF_CATEGORIES or not why_user or not question):
        return _error(CODE_SCHEMA_VIOLATION,
                      "category must be one of {0} and both texts must be nonempty"
                      .format(list(_HANDOFF_CATEGORIES)))
    path = _artifact_path(governance_dir, goal, state_dir)
    from governance_store import StoreError, _TargetLock
    try:
        with _TargetLock(path, timeout_seconds):
            artifact, err = _load_artifact(path, goal, None)
            if err is not None:
                return err
            path_state = _as_path_state(artifact)
            handoff = path_state.get("handoff")
            if artifact["state"] != "PARKED" or not isinstance(handoff, dict):
                return _error(CODE_SCHEMA_VIOLATION,
                              "handoff notes apply only to a PARKED goal with a handoff")
            handoff["needs_user_decision"] = {
                "category": category, "why_user": why_user,
                "question": question,
            }
            _append_history(artifact, "handoff_note",
                            note="{0}: {1}".format(category, question))
            _save(path, artifact)
            return {"goal_id": goal, "state": artifact["state"],
                    "handoff": handoff,
                    "progress_summary": _progress_summary(artifact)}
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def record_advance_round_limit_edit(artifact, record):
    """Append an adapter round-limit edit to the current path (idempotent)."""
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    for existing in path.get("round_limit_extensions", []):
        if all(existing.get(key) == record.get(key)
               for key in ("old_max_rounds", "new_max_rounds",
                           "rounds_started", "reason")):
            return False
    entry = {
        "at": _now_iso(),
        "path_id": path.get("path_id"),
        **record,
        "artifact_revision": int(artifact.get("revision", 0)),
    }
    path.setdefault("round_limit_extensions", []).append(entry)
    path_state.setdefault("round_limit_extensions", []).append(entry)
    return True


# ── status / mapping faces ─────────────────────────────────────────────────


def goal_status(goal_id, *, governance_dir, state_dir=None,
                config=None) -> dict:
    """Machine-readable bridge state for one goal."""
    goal = _require_goal_id(goal_id)
    if goal is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "goal_id must match [A-Za-z0-9][A-Za-z0-9._-]* "
                      "(got {0!r})".format(goal_id))
    path = _artifact_path(governance_dir, goal, state_dir)
    artifact, err = _load_artifact(path, goal, config
                                   or DEFAULT_BUDGET_CONFIG)
    if err is not None:
        return err
    return _status_from_artifact(artifact)


def _status_from_artifact(artifact) -> dict:
    """Project a loaded or just-persisted goal artifact without rereading it."""
    result = {
        "goal_id": artifact["goal_id"],
        "state": artifact["state"],
        "revision": artifact["revision"],
        "artifact_revision": artifact["revision"],
        "rules_version": artifact["rules_version"],
        "task_ref": artifact["task_ref"],
        "zones": artifact["budget_consumption"],
        "scope_ruling": artifact["scope_ruling"],
        "open_unauthorized_attempts":
            len(artifact["unauthorized_attempts"]),
        "generated_at": _now_iso(),
        "path_state": _as_path_state(artifact),
        "path_budget": _path_budget_summary(artifact),
        "progress_summary": _progress_summary(artifact),
        "current_path_id": _as_path_state(artifact).get("current_path_id"),
        "disclosures": _source_disclosures(artifact),
    }
    if artifact["state"] in ("DRAINING", "CHECKPOINTED"):
        result["legacy_recovery_token"] = _legacy_recovery_token(artifact)
    if "intent_sha256" in artifact:
        try:
            used = _bound_usage(artifact)
            effective = _effective_budget_config(artifact)
            zones = _judge_bound_usage(used, effective)["zones"]
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        unmeasured = sorted(artifact["budget_config"].keys() - used.keys())
        signals = {zone["zone"] for zone in zones.values()}
        signal = "unknown" if unmeasured else "safe"
        for candidate in ("warning", "danger"):
            if candidate in signals:
                signal = candidate
        result.update({key: artifact[key] for key in _INTENT_FIELDS},
                      obligations=artifact["obligations"], zones=zones,
                      checkpoint_materialized=artifact["checkpoint_materialized"],
                      budget_signal=signal, unmeasured_dimensions=unmeasured,
                      usage_source={
                          dimension: artifact.get("usage_source", {}).get(
                              dimension, "unknown")
                          for dimension in artifact["budget_config"]})
        if "native_dsh" in artifact:
            result["native_dsh"] = artifact["native_dsh"]
        if "tree_stop" in artifact:
            result["tree_stop"] = artifact["tree_stop"]
        if "direct_work" in artifact:
            result["execution_packet"] = {"goal_id": artifact["goal_id"],
                                          "contract_sha256": artifact["contract_sha256"],
                                          **artifact["direct_work"]}
    return result


def render_status_text(status: dict) -> str:
    lines = ["state={0}".format(status.get("state")),
             "goal_id={0}".format(status.get("goal_id")),
             "revision={0}".format(status.get("revision")),
             "rules_version={0}".format(status.get("rules_version"))]
    for dimension in sorted(status.get("zones") or {}):
        zone = status["zones"][dimension]
        lines.append("dimension={0} used={1} limit={2} zone={3}".format(
            dimension, zone.get("used"), zone.get("limit"),
            zone.get("zone")))
    summary = status.get("progress_summary") or {}
    current = next((item for item in summary.get("paths", [])
                    if item.get("path_id") == summary.get("current_path_id")), {})
    lines.append("path={0}".format(summary.get("current_path_id")))
    lines.append("path_attempt={0}".format(current.get("work_rounds", 0)))
    lines.append("accepted={0}".format(current.get("accepted_results", 0)))
    lines.append("refusals={0}".format(summary.get("refusals", 0)))
    lines.append("parked={0}".format(str(bool(summary.get("parked"))).lower()))
    handoff = summary.get("handoff") or {}
    lines.append("handoff={0}".format(handoff.get("handoff_id", "")))
    lines.append("round_limit_extensions={0}".format(
        len(summary.get("round_limit_extensions") or [])))
    return "\n".join(lines) + "\n"


def render_mapping_text() -> str:
    """Grep-anchor rendering of the ① state-transition table."""
    lines = ["# FEAT-097/FIX-688 goal-bridge state mapping (data table)"]
    for (source, trigger), target in sorted(STATE_TRANSITIONS.items()):
        lines.append("{0} --{1}--> {2}".format(source, trigger, target))
    lines.append("rule=budget-line-with-progress reminds; budget-line-no-result "
                 "and stagnation require path-switch; empty-paths>=3 or "
                 "segment-menu-exhausted parks; blocked resume requires an "
                 "authorized ruling")
    return "\n".join(lines) + "\n"


# ── CLI (module composition root + engine thin-entry handler) ─────────────


def _configure_stdio() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — best-effort console hygiene
        pass


def add_goal_bridge_arguments(parser: argparse.ArgumentParser) -> None:
    """Option fact source for ``goal-bridge``."""
    parser.add_argument("--action", required=True,
                        choices=("record", "checkpoint", "ruling",
                                 "status", "judge", "thresholds",
                                 "mapping", "check-completion", "bind-intent",
                                 "accept-delivery", "path-switch",
                                 "handoff-note"))
    parser.add_argument("--goal", default="",
                        help="goal id ([A-Za-z0-9][A-Za-z0-9._-]*)")
    parser.add_argument("--intent", help="exact original user objective for bind-intent")
    parser.add_argument("--task", default="",
                        help="task ref stamped into the artifact")
    parser.add_argument("--rounds", type=int)
    parser.add_argument("--tokens", type=int)
    parser.add_argument("--seconds", type=float,
                        help="wall-clock seconds consumed")
    parser.add_argument("--cost", type=float)
    parser.add_argument("--in-flight", dest="in_flight",
                        action="store_true",
                        help="tag an IN-FLIGHT continuation (legacy DRAINING only)")
    parser.add_argument("--decision", default="",
                        help="scope ruling: reduce-scope / "
                             "extend-budget / continue / abort")
    parser.add_argument("--authorized-by", dest="authorized_by",
                        default="",
                        help="who authorized the ruling/resume (user)")
    parser.add_argument("--new-limit", dest="new_limits", default="",
                        help="comma list dimension=limit (e.g. "
                             "rounds=100,wall_clock=43200)")
    parser.add_argument("--path-id", dest="path_id", default="",
                        help="new path id for --action path-switch")
    parser.add_argument("--switch-type", dest="switch_type", default="",
                        help="switch menu id for --action path-switch")
    parser.add_argument("--idea", default="",
                        help="one-sentence new idea for --action path-switch")
    parser.add_argument("--stagnation-evidence", dest="stagnation_evidence",
                        default="",
                        help="stagnation evidence containing trigger_id=<id>")
    parser.add_argument("--user-decision-category", dest="user_decision_category",
                        default="",
                        help="handoff-note category: 要什么/不可反悔/担风险/授权")
    parser.add_argument("--user-decision-why", dest="user_decision_why",
                        default="", help="why only the user can decide")
    parser.add_argument("--user-decision-question", dest="user_decision_question",
                        default="", help="handoff-note question text")
    parser.add_argument("--rules-version", dest="rules_version",
                        default="")
    obligations = parser.add_mutually_exclusive_group()
    obligations.add_argument("--obligations", default="",
                             help="comma list of open obligation ids stamped into the checkpoint")
    obligations.add_argument("--clear-obligations", action="store_true",
                             help="checkpoint with an explicitly reconciled empty obligation list")
    parser.add_argument("--text", action="store_true",
                        help="grep-anchor text rendering (thresholds/"
                             "mapping/status)")


def _parse_new_limits(raw):
    limits = {}
    for item in str(raw or "").split(","):
        item = item.strip()
        if not item or "=" not in item:
            continue
        key, value = item.split("=", 1)
        try:
            limits[key.strip()] = float(value)
        except ValueError:
            continue
    return limits


def _emit(payload, *, refused=None) -> int:
    """Print the JSON payload; exit 0 ok / 2 refusal or verdict."""
    exit_code = 2 if (payload.get("error") or refused) else 0
    try:
        if payload.get("error") or (exit_code and "error" not in payload):
            from cli_diagnostics import COMMAND_REMEDIES, variant_envelope
            members = variant_envelope(
                payload, remedy=COMMAND_REMEDIES["goal-bridge"])
            for key, value in members.items():
                if value is not None and payload.get(key) is None:
                    payload[key] = value
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


def _check_completion(goal_id, governance_dir):
    from delivery_acceptance import evaluate_delivery_acceptance

    verdict = evaluate_delivery_acceptance(Path(governance_dir).parent, goal_id=goal_id, required=True)
    if verdict["pass"]:
        goal = _require_goal_id(goal_id)
        if goal is None:
            return verdict
        artifact, err = _load_artifact(_artifact_path(governance_dir, goal), goal, DEFAULT_BUDGET_CONFIG)
        if err is not None:
            return {**err, "pass": False, "state": "FAIL"}
        if "contract_sha256" in artifact and artifact["contract_sha256"] != verdict["contract_sha256"]:
            return {**_error(CODE_SCHEMA_VIOLATION, "contract changed; bind an explicitly new goal"),
                    "pass": False, "state": "FAIL"}
    return verdict


def accept_bound_delivery(goal_id, governance_dir):
    """Close a non-DSH bound delivery under the same goal lock."""
    from governance_store import StoreError, _TargetLock
    from loop_workflow import accept_delivery
    from goal_planning import has_active_goal_work

    goal = _require_goal_id(goal_id)
    if not goal or bridge_disabled():
        return _error(CODE_SCHEMA_VIOLATION, "an enabled goal binding is required")
    path = _artifact_path(governance_dir, goal)
    try:
        with _TargetLock(path):
            artifact, error = _load_artifact(path, goal, DEFAULT_BUDGET_CONFIG)
            if error:
                return error
            if "native_dsh" in artifact:
                raise ValueError("complete this DSH goal through its native host")
            if "contract_sha256" not in artifact or artifact["state"] != "RUNNING" or artifact["obligations"]:
                raise ValueError("goal is unbound, paused, or has open obligations")
            if has_active_goal_work(Path(governance_dir), goal, artifact["task_ref"]):
                raise ValueError("goal has active work")

            return accept_delivery(Path(governance_dir).parent, goal)
    except (StoreError, OSError, ValueError) as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))


def cmd_goal_bridge(args, *, governance_dir) -> int:
    """Engine dispatch face — ``goal-bridge`` (all actions)."""
    _configure_stdio()
    action = getattr(args, "action", "status")
    goal = getattr(args, "goal", "") or ""
    clear_obligations = getattr(args, "clear_obligations", False)
    if clear_obligations and action != "checkpoint":
        return _emit(_error(CODE_SCHEMA_VIOLATION, "--clear-obligations requires --action checkpoint"))
    if action == "bind-intent":
        return _emit(bind_intent(goal, intent=getattr(args, "intent", None),
                                 governance_dir=governance_dir))
    if action == "accept-delivery":
        outcome = accept_bound_delivery(goal, governance_dir)
        return _emit(outcome, refused=outcome.get("decision") != "exit")
    if action == "check-completion":
        verdict = _check_completion(goal, governance_dir)
        return _emit(verdict, refused=not verdict["pass"])
    if action == "thresholds":
        if getattr(args, "text", False):
            print(render_thresholds_text(), end="")
            return 0
        return _emit({"config": DEFAULT_BUDGET_CONFIG,
                      "path_stagnation_rounds": PATH_STAGNATION_ROUNDS,
                      "path_park_after_empty_paths": PATH_PARK_AFTER_EMPTY_PATHS,
                      "switch_menu": list(SWITCH_MENU)})
    if action == "mapping":
        if getattr(args, "text", False):
            print(render_mapping_text(), end="")
            return 0
        return _emit({"transitions": {
            "{0}--{1}".format(k[0], k[1]): v for k, v in
            sorted(STATE_TRANSITIONS.items())}})
    if action == "judge":
        judged = judge_budget(
            rounds=getattr(args, "rounds", None),
            tokens=getattr(args, "tokens", None),
            seconds=getattr(args, "seconds", None),
            cost=getattr(args, "cost", None))
        return _emit(judged,
                     refused=judged.get("any_danger") if bridge_disabled() else False)
    if action == "record":
        return _emit(record_execution(
            goal, rounds=getattr(args, "rounds", None),
            tokens=getattr(args, "tokens", None),
            seconds=getattr(args, "seconds", None),
            cost=getattr(args, "cost", None),
            in_flight=bool(getattr(args, "in_flight", False)),
            task_ref=getattr(args, "task", ""),
            governance_dir=governance_dir),
            refused=False)
    if action == "checkpoint":
        obligations = [
            {"obligation_id": item.strip()}
            for item in str(getattr(args, "obligations", "")).split(",")
            if item.strip()]
        payload = write_checkpoint(
            goal, task_ref=getattr(args, "task", ""),
            obligations=[] if clear_obligations else obligations or None,
            governance_dir=governance_dir,
            rules_version=getattr(args, "rules_version", "") or None)
        return _emit(payload, refused=bool(payload.get("error")))
    if action == "ruling":
        payload = record_ruling(
            goal, decision=getattr(args, "decision", ""),
            authorized_by=getattr(args, "authorized_by", ""),
            new_limits=_parse_new_limits(
                getattr(args, "new_limits", "")),
            governance_dir=governance_dir,
            rules_version=getattr(args, "rules_version", "") or None)
        return _emit(payload, refused=bool(payload.get("error")))
    if action == "path-switch":
        payload = record_path_switch(
            goal,
            path_id=getattr(args, "path_id", ""),
            switch_type=getattr(args, "switch_type", ""),
            idea=getattr(args, "idea", ""),
            stagnation_evidence=getattr(args, "stagnation_evidence", ""),
            governance_dir=governance_dir)
        return _emit(payload, refused=bool(payload.get("error")))
    if action == "handoff-note":
        payload = record_handoff_note(
            goal,
            category=getattr(args, "user_decision_category", ""),
            why_user=getattr(args, "user_decision_why", ""),
            question=getattr(args, "user_decision_question", ""),
            governance_dir=governance_dir)
        return _emit(payload, refused=bool(payload.get("error")))
    # status
    payload = goal_status(goal, governance_dir=governance_dir)
    if getattr(args, "text", False) and not payload.get("error"):
        print(render_status_text(payload), end="")
        return 0
    return _emit(payload)


def build_parser():
    """Module-owned composition root (the engine wires dispatch only)."""
    parser = argparse.ArgumentParser(
        prog="goal_bridge.py",
        description="FEAT-097/FIX-688 goal↔budget bridge — path-scoped "
                    "budget review, path-switch registration, goal parking "
                    "handoff and resume authorization")
    parser.add_argument("--project-root", default=".",
                        help="host project root (default: cwd)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("goal-bridge", help="the bridge CLI (all actions)")
    add_goal_bridge_arguments(p)
    return parser


def main(argv=None) -> int:
    """CLI entry — JSON on stdout; exit 0 ok / 2 refusal (fail-closed)."""
    _configure_stdio()
    args = build_parser().parse_args(argv)
    governance_dir = (Path(getattr(args, "project_root", ".") or ".")
                      / GOVERNANCE_DIR_NAME)
    return cmd_goal_bridge(args, governance_dir=governance_dir)


if __name__ == "__main__":
    sys.exit(main())
