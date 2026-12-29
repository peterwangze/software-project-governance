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
  ⑤ FIX-690 审查线 — 审查线（task+gate）的到限轮写线级 ``line_pending``
     / 停放 ``line_parked``（更新 ``line_switch_index``/``line_paths``），
     只换思路不停会话；审查账本是事实源，标记只披露和加速；没有原生
     绑定的登记轮按 ``observed_loop`` 的单元与 attempt 归属到**观察时**
     的门（归不进的按没有结论处理；未归属的轮数在 ``line_review`` 里
     披露）。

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
import copy
import fnmatch
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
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
    "LINE_PARK_AFTER_SWITCHES",
    "PATH_PARK_AFTER_EMPTY_PATHS",
    "PATH_STAGNATION_ROUNDS",
    "GoalFieldError",
    "STATES",
    "STATE_TRANSITIONS",
    "SWITCH_MENU",
    "goal_compare_times",
    "goal_field_bool",
    "goal_field_checked",
    "goal_field_dict",
    "goal_field_int",
    "goal_field_list",
    "goal_field_nullable",
    "goal_field_optional_str",
    "goal_field_str",
    "goal_parse_time",
    "add_goal_bridge_arguments",
    "bind_intent",
    "build_parser",
    "cmd_goal_bridge",
    "decider_is_user",
    "goal_status",
    "judge_budget",
    "line_key_for",
    "line_path_records",
    "line_review_coverage",
    "main",
    "note_review_accepted",
    "note_review_segment_limit",
    "parse_path_switch_marker",
    "reconcile_line_markers",
    "record_advance_round_limit_edit",
    "record_execution",
    "record_handoff_note",
    "record_path_switch",
    "record_ruling",
    "render_mapping_text",
    "render_path_switch_marker",
    "render_status_text",
    "render_switch_menu_text",
    "render_thresholds_text",
    "review_path_window",
    "task_line_events",
    "task_line_parked_row",
    "task_line_parking_handoff",
    "task_line_state",
    "validate_path_record_fields",
    "verified_task_line_path_records",
    "verify_user_decision",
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

#: FIX-690 §3.1: the review line (task+gate) parks after this many
#: consecutive path switches without an accepted result.  Same value as
#: ``PATH_PARK_AFTER_EMPTY_PATHS`` but a DIFFERENT count (line-level
#: switches, never the target-level empty-path count).
LINE_PARK_AFTER_SWITCHES = 3

#: FIX-690 §1.3: the third trigger source recorded on line markers.
LINE_TRIGGER_SOURCE = "review_segment_limit"

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

#: FIX-717 E1: the path-record field validation, its menu/regexes and the
#: task-level event readers live in the low-level ``task_line_events``
#: module (no ``goal_bridge`` import there).  ``goal_bridge`` re-exports the
#: exact same objects so the public names and existing underscore imports
#: stay available — one validation, one regex, one menu.
from task_line_events import (  # noqa: E402
    PATH_SWITCH_MARKER_PREFIX,
    SWITCH_MENU,
    TASK_LINE_PARKED_TYPE,
    TASK_LINE_PATH_TYPE,
    _GOAL_ID_RE,
    _PATH_SWITCH_MARKER_RE,
    _PATH_TRIGGER_ID_RE,
    _REVIEW_ROUND_RE,
    _SWITCH_IDS,
    _normalized_idea,
    _validate_unresolved_findings,
    parse_path_switch_marker,
    render_path_switch_marker,
    task_line_events,
    task_line_parked_row,
    task_line_parking_handoff,
    task_line_rows,
    validate_path_record_fields,
)

#: FIX-690 §2.1: a line key is ``<task>:<gate>`` (the review line identity).
_LINE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9][A-Za-z0-9._-]*$")
_DEC_ID_RE = re.compile(r"^DEC-\d+$")
_EVD_ID_RE = re.compile(r"\bEVD-\d+\b")
_TECH_DEC_ID_RE = re.compile(r"\bDEC-\d+\b")
_UNRESOLVED_DISCLOSURE_LIMIT = 200

#: Mirror of ``checks.review_fuse.FUSE_FALLBACK_LIMIT`` for the case where
#: that module cannot even be imported (K1R 备注 6): status and the line
#: registration must not crash on a packaging problem. The value is the
#: same conservative M the registry fallback uses.
_SEGMENT_LIMIT_MIRROR = 3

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

_PATH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_INTENT_FIELDS = ("original_intent", "intent_sha256", "contract_sha256")
_ARTIFACT_REQUIRED_FIELDS = (
    "schema_version", "goal_id", "task_ref", "state", "revision",
    "rules_version", "budget_config", "budget_consumption", "ledger",
    "obligations", "scope_ruling", "transition_history",
    "unauthorized_attempts", "created_at", "updated_at")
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
    history = goal_field_list(
        artifact, "scope_ruling_history", "scope_ruling_history",
        default=[])
    for ruling in history:
        ruling = goal_field_checked(
            ruling, "scope_ruling_history[]", "dict")
        limits.update(_normalized_limits(goal_field_nullable(
            ruling, "new_limits", "scope_ruling_history[].new_limits",
            kind="dict", default={}) or {}))
    scope_ruling = goal_field_nullable(
        artifact, "scope_ruling", "scope_ruling", kind="dict",
        default=None)
    if scope_ruling:
        limits.update(_normalized_limits(goal_field_nullable(
            scope_ruling, "new_limits", "scope_ruling.new_limits",
            kind="dict", default={}) or {}))
    return limits


def _effective_budget_config(artifact) -> dict:
    """Per-dimension config with the effective budget-line source/ratio.

    ``source="user"`` dimensions use the configured limit as the boundary
    (danger_ratio 1.0); ``source="default"`` dimensions use
    ``limit × danger_ratio``.  Legacy records without ``source`` infer user
    from ``native_dsh``, a recorded ruling limit, or a non-default limit
    (the latter is disclosed as ``LEGACY_LIMIT_UNVERIFIED``).
    """
    config = goal_field_dict(
        artifact, "budget_config", "budget_config",
        artifact_path=None, default={})
    native = "native_dsh" in artifact
    ruling_limits = _historical_limits(artifact)
    effective = {}
    for dimension, spec in config.items():
        if not isinstance(spec, dict):
            continue
        item = dict(spec)
        field_base = "budget_config[{0!r}]".format(dimension)
        source = goal_field_nullable(
            item, "source", field_base + ".source", kind="str", default=None)
        # Validate a configured limit before any inference arithmetic; a
        # present bad limit must not be silently coerced through ``or 0``.
        configured_number = _budget_spec_number(
            item, "limit", field_base + ".limit", default=None)
        if configured_number is not None:
            _budget_float_value(configured_number, field_base + ".limit")
        if source not in ("user", "default"):
            default_limit = (DEFAULT_BUDGET_CONFIG.get(dimension) or {}).get("limit")
            configured = configured_number
            if native:
                source = "user"
            elif dimension in ruling_limits:
                source = "user"
                item["limit"] = ruling_limits[dimension]
            elif (default_limit is not None
                  and _budget_float_value(
                      configured if configured is not None else 0,
                      field_base + ".limit")
                  != _budget_float_value(default_limit, field_base + ".limit")):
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


def _budget_float_value(value, field, *, nonnegative=True):
    if not _goal_finite_number_ok(value, nonnegative=nonnegative):
        raise GoalFieldError(
            field, "must be a finite {0}number, got {1!r}".format(
                "non-negative " if nonnegative else "", value))
    try:
        return float(value)
    except (OverflowError, ValueError, TypeError):
        raise GoalFieldError(
            field, "must be a finite {0}number, got {1!r}".format(
                "non-negative " if nonnegative else "", value))


def _budget_spec_number(spec, key, field, *, default):
    if not isinstance(spec, dict):
        raise GoalFieldError(field, "container must be an object")
    if key not in spec:
        return default
    return goal_field_number(
        spec, key, field, default=default, nonnegative=True)


def _budget_allowance(spec, field_base="budget_config") -> float:
    limit = _budget_float_value(
        _budget_spec_number(spec, "limit", field_base + ".limit", default=0),
        field_base + ".limit")
    source = goal_field_nullable(
        spec, "source", field_base + ".source", kind="str", default=None)
    if source == "user":
        return limit
    danger = _budget_float_value(
        _budget_spec_number(spec, "danger_ratio",
                            field_base + ".danger_ratio", default=1.0),
        field_base + ".danger_ratio")
    try:
        threshold = limit * danger
    except OverflowError:
        raise GoalFieldError(
            field_base + ".danger_ratio",
            "budget threshold is not finite")
    if not math.isfinite(threshold):
        raise GoalFieldError(
            field_base + ".danger_ratio",
            "budget threshold is not finite")
    return threshold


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
        field_base = "budget_config[{0!r}]".format(dimension)
        limit = _budget_float_value(
            _budget_spec_number(spec, "limit", field_base + ".limit", default=0),
            field_base + ".limit")
        if limit <= 0:
            continue
        effective = dict(spec)
        if goal_field_nullable(effective, "source",
                               field_base + ".source", kind="str",
                               default=None) == "user":
            effective["danger_ratio"] = 1.0
        danger = _budget_float_value(
            _budget_spec_number(effective, "danger_ratio",
                                field_base + ".danger_ratio", default=1.0),
            field_base + ".danger_ratio")
        warn = _budget_float_value(
            _budget_spec_number(effective, "warn_ratio",
                                field_base + ".warn_ratio", default=1.0),
            field_base + ".warn_ratio")
        share = usage[dimension] / limit
        if share >= danger:
            zone = "danger"
            advisory.append(dimension)
        elif share >= warn:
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
    lines.append("line_park_after_switches={0}"
                 .format(LINE_PARK_AFTER_SWITCHES))
    lines.append("rule=budget-line-with-progress->remind; "
                 "budget-line-no-result->path-switch; "
                 "stagnation->path-switch; "
                 "review-line-limit->line-path-switch; "
                 "empty-paths>=3 or segment-menu-exhausted->PARKED; "
                 "line-switches>=3 or line-menu-exhausted->line-parked; "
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
        _validate_scope_ruling_limits(ruling.get("new_limits"))
    scope_ruling = artifact.get("scope_ruling")
    if scope_ruling is not None and not isinstance(scope_ruling, dict):
        raise ValueError("scope_ruling must be a record")
    if isinstance(scope_ruling, dict):
        _validate_scope_ruling_limits(scope_ruling.get("new_limits"))


def _validate_scope_ruling_limits(limits):
    if limits is None:
        return
    if not isinstance(limits, dict):
        raise ValueError("scope ruling new_limits must be a mapping")
    for dimension, value in limits.items():
        if not isinstance(dimension, str) or not _goal_finite_number_ok(
                value, nonnegative=True):
            raise ValueError(
                "scope ruling new_limits values must be finite non-negative numbers")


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
    # FIX-690 §3.1: the line-level collections are part of the machine shape;
    # a malformed value fails closed (never silently treated as "no lines").
    for key in ("line_paths", "line_path_history", "line_pending",
                "line_parked", "line_switch_index"):
        value = path_state.get(key)
        if value is not None and not isinstance(value, dict):
            raise ValueError("invalid {0} collection".format(key))
    for line_key, records in (path_state.get("line_paths") or {}).items():
        if not isinstance(line_key, str) or not isinstance(records, list):
            raise ValueError("invalid line path collection")
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("path_id"), str):
                raise ValueError("invalid line path record")
            if record.get("switch_type") not in (None, *_SWITCH_IDS):
                raise ValueError("invalid line path switch type")
    for line_key, entry in (path_state.get("line_pending") or {}).items():
        if not isinstance(line_key, str) or not isinstance(entry, dict):
            raise ValueError("invalid line pending marker")
        if not isinstance(entry.get("trigger_id"), str) or not entry["trigger_id"]:
            raise ValueError("line pending marker requires a trigger id")
    for line_key, entry in (path_state.get("line_parked") or {}).items():
        if (not isinstance(line_key, str) or not isinstance(entry, dict)
                or not isinstance(entry.get("handoff"), dict)):
            raise ValueError("invalid line parked marker")
    for line_key, value in (path_state.get("line_switch_index") or {}).items():
        if not isinstance(line_key, str) or type(value) is not int or value < 0:
            raise ValueError("invalid line switch index")


def _validate_bound_artifact(artifact):
    problem = _goal_artifact_shape_problem(artifact)
    if problem is not None:
        raise ValueError("goal artifact shape invalid: {0}: {1}".format(*problem))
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
        try:
            threshold = float(limit) * float(danger)
        except OverflowError:
            raise ValueError(
                f"invalid budget value for {dimension} danger threshold")
        _budget_number(threshold, f"{dimension} danger threshold", positive=True)
    if "path_state" in artifact:
        _validate_path_state(artifact["path_state"])
    watermark = artifact.get("progress_watermark")
    if watermark is not None and not isinstance(watermark, dict):
        raise ValueError("invalid progress watermark")
    if "usage_source" in artifact and not isinstance(artifact["usage_source"], dict):
        raise ValueError("invalid usage source")


def _bound_artifact_problem(artifact):
    """Return ``(field, reason)`` for a bound artifact invariant violation.

    Single implementation shared by the load boundary and the final write
    gate so cross-field rules (native binding, path state, tree stop) cannot
    drift between what is read and what is persisted.
    """
    try:
        if (type(artifact.get("schema_version")) is not int
                or artifact["schema_version"] != ARTIFACT_SCHEMA_VERSION):
            return "schema_version", "invalid goal artifact schema version"
        if any(key not in artifact for key in _ARTIFACT_REQUIRED_FIELDS):
            return "$", "bound goal artifact is missing required state fields"
        fields = _intent_fields(artifact.get("original_intent"),
                                artifact.get("contract_sha256"))
        if fields["intent_sha256"] != artifact.get("intent_sha256"):
            return "intent_sha256", "original intent SHA-256 mismatch"
        if type(artifact.get("checkpoint_materialized")) is not bool:
            return "checkpoint_materialized", \
                "invalid checkpoint_materialized flag"
        _validate_bound_artifact(artifact)
    except ValueError as exc:
        return "$", str(exc)
    if "native_dsh" in artifact:
        try:
            _validate_native_dsh(artifact["native_dsh"])
        except ValueError as exc:
            return "native_dsh", str(exc)
    if "direct_work" in artifact:
        if "native_dsh" not in artifact:
            return "direct_work", \
                "direct work requires a native goal binding"
        try:
            _validate_direct_work(artifact["direct_work"])
        except ValueError as exc:
            return "direct_work", str(exc)
    if "tree_stop" in artifact:
        stop = artifact["tree_stop"]
        try:
            _validate_tree_stop(stop)
        except ValueError as exc:
            return "tree_stop", str(exc)
        if ("native_dsh" not in artifact
                or stop.get("resumed_revision", stop["revision"])
                > artifact["native_dsh"]["revision"]
                or (stop["status"] == "PENDING"
                    and artifact["state"] == "RUNNING"
                    and "path_state" not in artifact)):
            return "tree_stop", \
                "tree stop does not match native goal state"
    return None


# ── artifact load/init ──────────────────────────────────────────────────────


def _new_artifact(goal_id, config) -> dict:
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "goal_id": goal_id,
        "task_ref": "",
        "state": "RUNNING",
        "revision": 0,
        "rules_version": _default_rules_version(),
        "budget_config": (json.loads(json.dumps(config))
                          if isinstance(config, dict) else {}),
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
    if not isinstance(loaded, dict):
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact at {0} is not a JSON object — refusing "
            "fail-closed".format(path))
    shape_error = _goal_artifact_shape_error(loaded, str(path))
    if shape_error is not None:
        return None, shape_error
    if loaded.get("goal_id") != goal_id:
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact at {0} is not goal {1!r} — refusing "
            "fail-closed".format(path, goal_id))
    if loaded.get("state") not in STATES:
        return None, _error(
            CODE_SCHEMA_VIOLATION,
            "checkpoint artifact carries unknown state {0!r} (closed "
            "set: {1})".format(loaded.get("state"), list(STATES)))
    copy_keys = (
        "task_ref", "state", "revision", "rules_version",
        "budget_config", "budget_consumption", "ledger",
        "obligations", "scope_ruling", "transition_history",
        "unauthorized_attempts", "created_at",
        "path_state", "progress_watermark", "usage_source",
        "scope_ruling_history")
    artifact = _new_artifact(goal_id,
                             loaded.get("budget_config") or config)
    for key in copy_keys:
        if key in loaded:
            artifact[key] = loaded[key]
    try:
        _validate_scope_rulings(artifact)
    except ValueError as exc:
        return None, _error(CODE_SCHEMA_VIOLATION,
                            "invalid goal artifact: {0}".format(exc))
    if any(key in loaded for key in (*_INTENT_FIELDS, "native_dsh", "tree_stop", "direct_work")):
        bound_keys = (
            *_ARTIFACT_REQUIRED_FIELDS, *copy_keys, *_INTENT_FIELDS,
            "checkpoint_materialized", "native_dsh", "direct_work",
            "tree_stop")
        candidate = {key: loaded[key] for key in bound_keys
                     if key in loaded}
        problem = _bound_artifact_problem(candidate)
        if problem is not None:
            return None, _error(
                CODE_SCHEMA_VIOLATION,
                "invalid bound goal artifact: {0}".format(problem[1]))
        artifact = candidate
    return artifact, None


def _validate_goal_artifact_for_write(artifact, path_text):
    """Final write gate: the same raw field contract as the load boundary."""
    problem = _goal_artifact_shape_problem(artifact)
    if problem is not None:
        field, message = problem
        raise GoalFieldError(field, message, artifact_path=path_text)
    if any(key in artifact for key in (*_INTENT_FIELDS, "native_dsh",
                                       "tree_stop", "direct_work")):
        bound_problem = _bound_artifact_problem(artifact)
        if bound_problem is not None:
            field, message = bound_problem
            raise GoalFieldError(field, message, artifact_path=path_text)


def _goal_revision_value(artifact, *, artifact_path=None, require_int=False):
    """Typed revision read for ordinary and bound artifacts.

    Ordinary historical artifacts may carry explicit null for display and
    usage-only records; operations that must increment the revision fail
    closed with an actionable field error before any business write.
    """
    value = goal_field_nullable(
        artifact, "revision", "revision", kind="int",
        artifact_path=artifact_path, default=None)
    if value is not None and value < 0:
        raise GoalFieldError(
            "revision", "must be a non-negative integer, got {0}".format(
                value), artifact_path=artifact_path)
    if require_int and value is None:
        raise GoalFieldError(
            "revision",
            "must be an integer before this operation can increment it; "
            "repair the artifact revision (for example set it to 0) or use "
            "an operation that does not require a revision increment",
            artifact_path=artifact_path)
    return value


def _increment_goal_revision(artifact, *, artifact_path=None):
    value = _goal_revision_value(
        artifact, artifact_path=artifact_path, require_int=True)
    artifact["revision"] = value + 1
    return artifact["revision"]


def _begin_goal_mutation(path, goal, config, *, artifact=None,
                         artifact_path=None):
    """Load + validate, then return an isolated working copy.

    No mutation entry modifies the loaded object.  The normalized copy is
    the only object business code touches; the original is synchronized
    only after final validation and the save succeed.
    """
    path_text = str(artifact_path or path)
    if artifact is None:
        loaded, err = _load_artifact(path, goal, config)
        if err is not None:
            return None, None, err
        original = None
    else:
        shape_error = _goal_artifact_shape_error(artifact, path_text)
        if shape_error is not None:
            return None, None, shape_error
        loaded = artifact
        original = artifact
    try:
        working = copy.deepcopy(loaded)
        _as_path_state(working, artifact_path=path_text)
    except GoalFieldError as exc:
        return None, None, _error(CODE_SCHEMA_VIOLATION, str(exc))
    return working, original, None


def _commit_goal_artifact(path, artifact, build_response, *,
                          original=None, artifact_path=None):
    """Revalidate the final copy, project the response, then save."""
    path_text = str(artifact_path or path)
    try:
        _validate_goal_artifact_for_write(artifact, path_text)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    try:
        response = build_response() if callable(build_response) else build_response
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    try:
        _save(path, artifact)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    if original is not None and original is not artifact:
        _sync_artifact_in_place(original, artifact)
    return response


def _sync_artifact_in_place(target, source):
    """Mirror a validated working copy into the caller-owned object,
    preserving existing dict/list object identities (the DSH adapter holds
    nested references such as ``tree_stop`` across the bridge call)."""
    for key in list(target.keys()):
        if key not in source:
            del target[key]
    for key, value in source.items():
        if key not in target:
            target[key] = value
        elif isinstance(target[key], dict) and isinstance(value, dict):
            _sync_artifact_in_place(target[key], value)
        elif isinstance(target[key], list) and isinstance(value, list):
            target[key][:] = value
        else:
            target[key] = value


def _trim(artifact) -> None:
    artifact["transition_history"] = \
        artifact["transition_history"][-_MAX_HISTORY:]
    artifact["unauthorized_attempts"] = \
        artifact["unauthorized_attempts"][-_MAX_UNAUTHORIZED:]
    path_state = artifact.get("path_state")
    if isinstance(path_state, dict):
        refusal_history = path_state.get("refusal_history")
        if isinstance(refusal_history, list):
            path_state["refusal_history"] = refusal_history[-_MAX_REFUSALS:]
        handoff_history = path_state.get("handoff_history")
        if isinstance(handoff_history, list):
            path_state["handoff_history"] = handoff_history[-_MAX_HISTORY:]
        line_history = path_state.get("line_path_history")
        if isinstance(line_history, dict):
            for line_key, records in list(line_history.items()):
                if isinstance(records, list):
                    line_history[line_key] = records[-_MAX_HISTORY:]
    history = artifact.get("scope_ruling_history")
    if isinstance(history, list):
        artifact["scope_ruling_history"] = history[-_MAX_HISTORY:]


def _save(path: Path, artifact) -> None:
    # Every writer (goal_bridge entries and the external DSH adapter's
    # direct save calls) passes this final validation gate before bytes
    # are written; the DSH loader rejects consumed-field errors earlier.
    _validate_goal_artifact_for_write(artifact, str(path))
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
            working, original, err = _begin_goal_mutation(
                path, goal, DEFAULT_BUDGET_CONFIG)
            if err is not None:
                return err
            artifact = working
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

            def build_bind_response():
                return {
                    "goal_id": goal, "unit_id": unit["flow_unit_id"],
                    "state": goal_field_str(artifact, "state", "state", default=""),
                    "revision": _goal_revision_value(
                        artifact, artifact_path=str(path)),
                    "idempotent": already_bound, **fields}

            if not already_bound:
                artifact.update(fields)
                artifact["checkpoint_materialized"] = (
                    goal_field_str(artifact, "state", "state", default="")
                    in ("CHECKPOINTED", "BLOCKED"))
                return _commit_goal_artifact(
                    path, artifact, build_bind_response, original=original)
            return build_bind_response()
    except StoreError as exc:
        return _error(CODE_LOCK_CONTENTION,
                      f"goal artifact lock busy: {exc.payload.get('detail', str(exc))}")
    except (OSError, ValueError) as exc:
        return _error(CODE_SCHEMA_VIOLATION, f"cannot bind goal intent: {exc}")


def _transition(artifact, trigger, *, note="") -> str:
    """Apply the DATA-table transition (fail-closed on unknown edges)."""
    current = goal_field_str(artifact, "state", "state", default="")
    edge = (current, trigger)
    target = STATE_TRANSITIONS.get(edge)
    if target is None:
        raise LookupError(edge)
    history = goal_field_list(
        artifact, "transition_history", "transition_history", default=[])
    history.append({
        "from": current, "to": target,
        "trigger": trigger, "at": _now_iso(), "note": note,
    })
    artifact["transition_history"] = history
    artifact["state"] = target
    return target


def _append_history(artifact, trigger, *, note="", **extra):
    current = goal_field_str(artifact, "state", "state", default="")
    history = goal_field_list(
        artifact, "transition_history", "transition_history", default=[])
    history.append({
        "from": current, "to": current,
        "trigger": trigger, "at": _now_iso(), "note": note, **extra,
    })
    artifact["transition_history"] = history


# ── path state helpers ──────────────────────────────────────────────────────


def _usage_values(artifact) -> dict:
    used = {}
    consumption = artifact.get("budget_consumption")
    if not isinstance(consumption, dict):
        return used
    for dimension, record in consumption.items():
        if not isinstance(record, dict) or "used" not in record:
            continue
        value = goal_field_number(
            record, "used",
            "budget_consumption[{0!r}].used".format(dimension),
            nonnegative=True)
        used[dimension] = _budget_float_value(
            value, "budget_consumption[{0!r}].used".format(dimension))
    return used


def _new_path_record(artifact, *, path_id, switch_type, idea,
                     stagnation_evidence="", attempted_paths=None,
                     trigger_reason=None, trigger_id=None,
                     unresolved_findings="") -> dict:
    used = _usage_values(artifact)
    config = _effective_budget_config(artifact)
    baseline = {dimension: used.get(dimension, 0.0)
                for dimension in _BUDGET_LINE_DIMENSIONS}
    allowance = {
        dimension: (_budget_allowance(
            config[dimension], "budget_config[{0!r}]".format(dimension))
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
        "unresolved_findings": unresolved_findings or "",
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


def _new_line_path_record(artifact, *, line_key, path_id, switch_type, idea,
                          stagnation_evidence="", attempted_paths=None,
                          trigger_reason=None, trigger_id=None,
                          trigger_review="", unresolved_findings="") -> dict:
    """FIX-690 §2.1/§3.1: one line-level path record (never ``paths[]``).

    The line record is the review line's own history: it carries the trigger
    round that ended the previous window and the unresolved findings that
    must ride into the new approach's first review round.  It deliberately
    has NO budget faces — budget/stagnation stay target-level.
    """
    return {
        "path_id": path_id,
        "line_key": line_key,
        "switch_type": switch_type,
        "idea": idea or "",
        "stagnation_evidence": stagnation_evidence or "",
        "unresolved_findings": unresolved_findings or "",
        "attempted_paths": list(attempted_paths or []),
        "trigger_reason": trigger_reason,
        "trigger_id": trigger_id,
        "trigger_review": trigger_review or "",
        "recorded_at": _now_iso(),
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
        "line_paths": {},
        "line_path_history": {},
        "line_pending": {},
        "line_parked": {},
        "line_switch_index": {},
    }


def _normalize_path_state(artifact, *, artifact_path=None,
                          in_place=False) -> dict:
    """The ONE path_state normalization implementation (read and write).

    Legal defaults are filled only for keys that are absent.  Existing
    values -- including the line-level collections, counts, histories and
    path records -- are preserved, including object identity for callers
    that already hold a normalized working path_state.  When ``in_place``
    is false the source is deep-copied first (read-only view); when true
    the caller-owned working dict is normalized without replacing it.
    Historical artifacts with no ``paths`` key or an empty ``paths`` array
    receive a default initial path without losing their existing line state.
    """
    if "path_state" not in artifact:
        return _fresh_path_state(artifact)
    raw = artifact["path_state"]
    if not isinstance(raw, dict):
        raise GoalFieldError(
            "path_state", "must be an object, got {0}".format(
                type(raw).__name__), artifact_path=artifact_path)
    normalized = raw if in_place else copy.deepcopy(raw)
    fresh = _fresh_path_state(artifact)
    # Capture original presence before any template filling: in-place
    # normalization makes raw and normalized the same dict, so checking
    # membership after filling would always see the fresh defaults.
    existing_current = raw.get("current_path_id", _GOAL_FIELD_UNSET)
    paths_present = "paths" in raw
    existing_paths = raw.get("paths")
    empty_segment_present = "empty_segment_path_ids" in raw
    if existing_current is not _GOAL_FIELD_UNSET \
            and not isinstance(existing_current, str):
        raise GoalFieldError(
            "path_state.current_path_id",
            "must be a string, got {0}".format(
                type(existing_current).__name__),
            artifact_path=artifact_path)
    if not paths_present or existing_paths == []:
        default_id = (existing_current if isinstance(existing_current, str)
                      and existing_current else fresh["current_path_id"])
        initial = copy.deepcopy(fresh["paths"][0])
        initial["path_id"] = default_id
        normalized["paths"] = [initial]
        normalized["current_path_id"] = default_id
    else:
        if not isinstance(existing_paths, list):
            raise GoalFieldError(
                "path_state.paths", "must be an array, got {0}".format(
                    type(existing_paths).__name__),
                artifact_path=artifact_path)
        template = fresh["paths"][0]
        normalized_paths = []
        normalized_existing = (existing_paths if in_place
                               else normalized.get("paths"))
        for index, item in enumerate(normalized_existing):
            field = "path_state.paths[{0}]".format(index)
            if not isinstance(item, dict):
                raise GoalFieldError(
                    field, "array item must be an object, got {0}".format(
                        type(item).__name__), artifact_path=artifact_path)
            for key, value in template.items():
                if key not in item:
                    item[key] = copy.deepcopy(value)
            normalized_paths.append(item)
        normalized["paths"] = normalized_paths
        if existing_current is _GOAL_FIELD_UNSET:
            first_id = (normalized_paths[0].get("path_id")
                        if normalized_paths else None)
            normalized["current_path_id"] = (
                first_id if isinstance(first_id, str) and first_id
                else fresh["current_path_id"])
    if "current_path_id" not in normalized:
        normalized["current_path_id"] = fresh["current_path_id"]
    for key, value in fresh.items():
        if key not in normalized:
            normalized[key] = copy.deepcopy(value)
    if not empty_segment_present:
        normalized["empty_segment_path_ids"] = [
            normalized["current_path_id"]]
    if normalized.get("line_pending", _GOAL_FIELD_UNSET) is None:
        normalized["line_pending"] = {}
    return normalized


def _as_path_state(artifact, *, copy_state=False, artifact_path=None) -> dict:
    """Single normalization entry for read and write paths.

    ``copy_state=True`` returns a normalized deep copy without touching
    the caller's artifact (read-only view).  The default normalizes the
    caller-owned working dict in place and keeps the same path_state
    object, so nested collections held by the entry stay live; only a
    working copy is ever passed by mutation entries.
    """
    normalized = _normalize_path_state(
        artifact, artifact_path=artifact_path, in_place=not copy_state)
    if not copy_state and artifact.get("path_state") is not normalized:
        artifact["path_state"] = normalized
    return normalized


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
            path["budget_allowance"][dimension] = _budget_allowance(
                config[dimension],
                "budget_config[{0!r}]".format(dimension))
            if not path["budget_triggered"].get(dimension):
                baseline = float(path["path_start_usage"].get(dimension, 0.0))
                path["budget_lines"][dimension] = baseline + path["budget_allowance"][dimension]


def _goal_path_budget_value(path, map_key, dimension, field_base, *,
                            artifact_path=None, default):
    values = goal_field_dict(
        path, map_key, field_base + "." + map_key,
        artifact_path=artifact_path, default={})
    return goal_field_number(
        values, dimension,
        "{0}.{1}[{2!r}]".format(field_base, map_key, dimension),
        artifact_path=artifact_path, default=default)


def _path_budget_summary(artifact, *, artifact_path=None, view=None) -> dict:
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    _, path_state = view
    path = _current_path(path_state)
    config = _effective_budget_config(artifact)
    used = _usage_values(artifact)
    summary = {"path_id": goal_field_optional_str(
        path, "path_id", "path_state.paths.path_id",
        artifact_path=artifact_path)}
    for dimension in _BUDGET_LINE_DIMENSIONS:
        if dimension not in config:
            continue
        field_base = "path_state.paths[{0!r}]".format(path.get("path_id"))
        baseline = float(_goal_path_budget_value(
            path, "path_start_usage", dimension, field_base,
            artifact_path=artifact_path, default=0.0))
        allowance = float(_goal_path_budget_value(
            path, "budget_allowance", dimension, field_base,
            artifact_path=artifact_path, default=0.0))
        line = float(_goal_path_budget_value(
            path, "budget_lines", dimension, field_base,
            artifact_path=artifact_path, default=baseline + allowance))
        triggered_map = goal_field_dict(
            path, "budget_triggered",
            field_base + ".budget_triggered",
            artifact_path=artifact_path, default={})
        triggered = goal_field_bool(
            triggered_map, dimension,
            "{0}.budget_triggered[{1!r}]".format(field_base, dimension),
            artifact_path=artifact_path, default=False)
        summary[dimension] = {
            "baseline": baseline,
            "allowance": allowance,
            "line": line,
            "used": used.get(dimension),
            "triggered": triggered,
        }
    return summary


def _progress_summary(artifact, *, artifact_path=None, view=None) -> dict:
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    _, path_state = view
    watermark = goal_field_nullable(
        artifact, "progress_watermark", "progress_watermark", kind="dict",
        artifact_path=artifact_path, default=None) or {}
    current_path_id = goal_field_optional_str(
        path_state, "current_path_id", "path_state.current_path_id",
        artifact_path=artifact_path)
    paths_raw = goal_field_list(
        path_state, "paths", "path_state.paths",
        artifact_path=artifact_path, default=[])
    paths = []
    for index, raw_path in enumerate(paths_raw):
        field_base = "path_state.paths[{0}]".format(index)
        path = goal_field_checked(
            raw_path, field_base, "dict", artifact_path=artifact_path)
        paths.append({
            "path_id": goal_field_optional_str(
                path, "path_id", field_base + ".path_id",
                artifact_path=artifact_path),
            "switch_type": goal_field_nullable(
                path, "switch_type", field_base + ".switch_type", kind="str",
                artifact_path=artifact_path, default=None),
            "idea": goal_field_optional_str(
                path, "idea", field_base + ".idea",
                artifact_path=artifact_path) or "",
            "work_rounds": goal_field_int(
                path, "work_rounds", field_base + ".work_rounds",
                artifact_path=artifact_path, default=0),
            "accepted_results": goal_field_int(
                path, "accepted_results", field_base + ".accepted_results",
                artifact_path=artifact_path, default=0),
            "ended_reason": goal_field_nullable(
                path, "ended_reason", field_base + ".ended_reason",
                kind="str", artifact_path=artifact_path, default=None),
            "stagnation_evidence": goal_field_optional_str(
                path, "stagnation_evidence",
                field_base + ".stagnation_evidence",
                artifact_path=artifact_path) or "",
        })
    pending_switch = goal_field_nullable(
        path_state, "pending_switch", "path_state.pending_switch",
        kind="dict", artifact_path=artifact_path, default=None) or {}
    return {
        "current_path_id": current_path_id,
        "paths": paths,
        "refusals": goal_field_int(
            path_state, "refusals", "path_state.refusals",
            artifact_path=artifact_path, default=0),
        "switch_pending": goal_field_bool(
            path_state, "switch_pending", "path_state.switch_pending",
            artifact_path=artifact_path, default=False),
        "pending_trigger_id": goal_field_optional_str(
            pending_switch, "trigger_id",
            "path_state.pending_switch.trigger_id",
            artifact_path=artifact_path),
        "parked": goal_field_bool(
            path_state, "parked", "path_state.parked",
            artifact_path=artifact_path, default=False),
        "handoff": goal_field_nullable(
            path_state, "handoff", "path_state.handoff", kind="dict",
            artifact_path=artifact_path, default=None),
        "round_limit_extensions": goal_field_list(
            path_state, "round_limit_extensions",
            "path_state.round_limit_extensions",
            artifact_path=artifact_path, default=[]),
        "last_recovery_revision": goal_field_int(
            path_state, "last_recovery_revision",
            "path_state.last_recovery_revision",
            artifact_path=artifact_path, default=0),
        "no_result_streak": goal_field_int(
            watermark, "no_result_streak", "progress_watermark.no_result_streak",
            artifact_path=artifact_path, default=0),
        "line_review": _line_review_summary(
            artifact, artifact_path=artifact_path, view=view),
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
    # FIX-690 §3.5: a pass with notes is an accepted result (the live data
    # writes APPROVED_WITH_NOTES with decision advance/exit).
    accepted_results = ("APPROVED", "APPROVED_WITH_NOTES")
    approved = sum(
        1 for item in history
        if isinstance(item, dict) and item.get("result") in accepted_results
        and item.get("decision") in ("advance", "exit"))
    gate_state = unit.get("gate_state") if isinstance(unit.get("gate_state"), dict) else {}
    loop_state = unit.get("loop_state") if isinstance(unit.get("loop_state"), dict) else {}
    completed = (unit.get("runtime_status") == "completed"
                 or (gate_state.get("status") == "passed"
                     and gate_state.get("last_result") in accepted_results))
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
    watermark = _goal_watermark(artifact, default={}) or {}
    previous_units = goal_field_dict(
        watermark, "units", "progress_watermark.units", default={})
    marker_delivery = goal_field_bool(
        watermark, "delivery_pass", "progress_watermark.delivery_pass",
        default=False)
    accepted_since = {}
    gate_event = False
    review_active = False
    for unit_id, current in snapshot.items():
        previous = _watermark_unit_entry(
            previous_units, unit_id, "progress_watermark.units")
        if current["gate_count"] > goal_field_int(
                previous, "gate_count",
                "progress_watermark.units[{0!r}].gate_count".format(unit_id),
                default=0):
            gate_event = True
        if (current["approved_count"] > goal_field_int(
                previous, "approved_count",
                "progress_watermark.units[{0!r}].approved_count".format(
                    unit_id), default=0)
                or (current["completed"] and not goal_field_bool(
                    previous, "completed",
                    "progress_watermark.units[{0!r}].completed".format(
                        unit_id), default=False))):
            accepted_since[unit_id] = current
        review_active = review_active or current["review_active"]
    accepted_evidence = bool(delivery) or any(
        current["approved_count"] or current["completed"]
        for current in snapshot.values())
    accepted_new = ((delivery and not marker_delivery)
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


def _watermark_unit_entry(units, unit_id, field_base, *,
                          artifact_path=None) -> dict:
    """Typed per-unit baseline read: missing key/fields are legal historical
    defaults; a present value of the wrong type fails closed with unit id."""
    if not isinstance(units, dict):
        raise GoalFieldError(
            field_base, "must be an object, got {0}".format(
                type(units).__name__), artifact_path=artifact_path)
    field = "{0}[{1!r}]".format(field_base, unit_id)
    if unit_id not in units:
        return {}
    return goal_field_dict(
        units, unit_id, field, artifact_path=artifact_path)


def _accepted_after_marker(progress, marker, *, field_base="accepted_marker",
                           artifact_path=None) -> bool:
    """Compare runtime progress with a persisted accepted-result baseline.

    Missing marker/units/fields are legal historical defaults (zero/False);
    any present wrong value raises GoalFieldError with its unit-qualified
    field location instead of being coerced or treated as an empty baseline.
    """
    if marker is None:
        marker = {}
    marker = goal_field_checked(
        marker, field_base, "dict", artifact_path=artifact_path)
    marker_delivery = goal_field_bool(
        marker, "delivery_pass", field_base + ".delivery_pass",
        artifact_path=artifact_path, default=False)
    if progress["delivery_pass"] and not marker_delivery:
        return True
    units = goal_field_dict(
        marker, "units", field_base + ".units",
        artifact_path=artifact_path, default={})
    for unit_id, current in progress["snapshot"].items():
        previous = _watermark_unit_entry(
            units, unit_id, field_base + ".units",
            artifact_path=artifact_path)
        approved = goal_field_int(
            previous, "approved_count",
            "{0}.units[{1!r}].approved_count".format(field_base, unit_id),
            artifact_path=artifact_path, default=0)
        completed = goal_field_bool(
            previous, "completed",
            "{0}.units[{1!r}].completed".format(field_base, unit_id),
            artifact_path=artifact_path, default=False)
        if (current["approved_count"] > approved
                or (current["completed"] and not completed)):
            return True
    return False


def _marker_from_watermark(artifact) -> dict:
    watermark = _goal_watermark(artifact, default={}) or {}
    return {
        "delivery_pass": goal_field_bool(
            watermark, "delivery_pass", "progress_watermark.delivery_pass",
            default=False),
        "units": goal_field_dict(
            watermark, "units", "progress_watermark.units", default={}),
    }


def _record_accepted(artifact, path_state) -> None:
    path = _current_path(path_state)
    accepted = goal_field_int(
        path, "accepted_results", "path_state.paths[].accepted_results",
        default=0)
    path["accepted_results"] = accepted + 1
    path_state["path_has_accepted"] = True
    path_state["consecutive_empty_paths"] = 0
    path_state["empty_segment_path_ids"] = []
    watermark = _goal_watermark(artifact, default=None)
    if watermark is not None:
        goal_field_int(
            watermark, "no_result_streak",
            "progress_watermark.no_result_streak", default=0)
        watermark["no_result_streak"] = 0


# ── FIX-690: review lines (task+gate) — the third trigger source ─────────
#
# The review line is (task, gate), independent of the target-level path.
# Line state lives ONLY in the line-level collections
# (``line_paths``/``line_path_history``/``line_pending``/``line_parked``/
# ``line_switch_index``); the target-level ``paths``/``switch_pending``/
# ``path_has_accepted``/``no_result_streak``/``empty_segment_path_ids`` are
# never written by the review-limit trigger or the line registration
# (RD-K2-M-3).  The review ledger is the source of truth: markers only
# disclose and accelerate, they are never a gate (design §3.1).


def line_key_for(task_id, gate) -> str:
    return "{0}:{1}".format(str(task_id or ""), str(gate or ""))


def _line_key_parts(line_key):
    task_id, _, gate = str(line_key or "").partition(":")
    return task_id, gate


def _truncate_text(value, limit=_UNRESOLVED_DISCLOSURE_LIMIT) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "…"


def _review_round_number(value):
    """Parse ``REVIEW-<task>-R<n>`` (optional reviewer suffix) to ``n``."""
    match = _REVIEW_ROUND_RE.match(str(value or "").strip())
    return int(match.group(1)) if match else None


def _line_switch_used_types(path_state, line_key, *, artifact_path=None) -> list:
    used = []
    line_paths = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths",
        artifact_path=artifact_path, default={})
    records = goal_field_list(
        line_paths, line_key,
        "path_state.line_paths[{0!r}]".format(line_key),
        artifact_path=artifact_path, default=[])
    for index, record in enumerate(records):
        record_field = "path_state.line_paths[{0!r}][{1}]".format(
            line_key, index)
        record = goal_field_checked(
            record, record_field, "dict", artifact_path=artifact_path)
        switch_type = goal_field_nullable(
            record, "switch_type", record_field + ".switch_type", kind="str",
            artifact_path=artifact_path, default=None)
        if switch_type:
            used.append(switch_type)
    return used


def _line_path_brief(record, *, artifact_path=None,
                     field_base="line_path_record") -> dict:
    if not isinstance(record, dict):
        record = goal_field_checked(
            record, field_base, "dict", artifact_path=artifact_path)
    return {
        "path_id": goal_field_optional_str(
            record, "path_id", field_base + ".path_id",
            artifact_path=artifact_path),
        "switch_type": goal_field_nullable(
            record, "switch_type", field_base + ".switch_type", kind="str",
            artifact_path=artifact_path, default=None),
        "idea": goal_field_optional_str(
            record, "idea", field_base + ".idea",
            artifact_path=artifact_path),
        "unresolved_findings": goal_field_optional_str(
            record, "unresolved_findings", field_base + ".unresolved_findings",
            artifact_path=artifact_path),
        "trigger_review": goal_field_optional_str(
            record, "trigger_review", field_base + ".trigger_review",
            artifact_path=artifact_path),
        "trigger_id": goal_field_optional_str(
            record, "trigger_id", field_base + ".trigger_id",
            artifact_path=artifact_path),
        "recorded_at": goal_field_optional_str(
            record, "recorded_at", field_base + ".recorded_at",
            artifact_path=artifact_path),
    }


def _last_line_unresolved(path_state, line_key, *, artifact_path=None) -> str:
    line_paths = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths",
        artifact_path=artifact_path, default={})
    records = goal_field_list(
        line_paths, line_key,
        "path_state.line_paths[{0!r}]".format(line_key),
        artifact_path=artifact_path, default=[])
    for index in range(len(records) - 1, -1, -1):
        record = goal_field_checked(
            records[index],
            "path_state.line_paths[{0!r}][{1}]".format(line_key, index),
            "dict", artifact_path=artifact_path)
        value = goal_field_optional_str(
            record, "unresolved_findings",
            "path_state.line_paths[{0!r}][{1}].unresolved_findings".format(
                line_key, index), artifact_path=artifact_path)
        if value:
            return str(value)
    return ""


def _review_segment_limit() -> int:
    """M from the registry ``review_segment_fuse.max_rework_rounds``.

    K1R 备注 6: a module that cannot even be imported falls back to the
    commented mirror constant instead of raising through ``status`` /
    ``path-switch``; once imported, the registry's own fallback applies.
    """
    try:
        from checks.review_fuse import FUSE_FALLBACK_LIMIT, load_segment_fuse_limit
    except Exception:  # noqa: BLE001 — packaging problem: mirrored fallback
        return _SEGMENT_LIMIT_MIRROR
    try:
        limit, _warnings = load_segment_fuse_limit()
        return int(limit)
    except Exception:  # noqa: BLE001 — reuse the shared fallback (N-14)
        return FUSE_FALLBACK_LIMIT


def _runtime_unit_gate_views(governance_dir) -> dict:
    """Read-only per-unit gate view for observed review rounds (K-05).

    ``{flow_unit_id: {"current_gate": str, "history": [gate, ...]}}`` —
    ``history[i]`` is the gate id of the unit's (i+1)-th processed gate
    result (``gate_history[i]["gate"]``; ``""`` when that record carries
    no gate).  Only called when a review event needs the ``observed_loop``
    mapping; a missing or unreadable runtime raises ``ValueError`` so the
    caller reports "no conclusion" instead of silently treating the rounds
    as absent.
    """
    path = Path(governance_dir) / "flow-unit-runtime.json"
    if not path.is_file():
        raise ValueError(
            "loop runtime missing ({0}) — observed review rounds cannot be "
            "mapped to a line".format(path))
    try:
        raw = path.read_bytes()
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("flow-unit-runtime.json is too large to read")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("loop runtime unreadable: {0}".format(exc)) from exc
    if not isinstance(data, dict) or not isinstance(data.get("flow_units"), list):
        raise ValueError("loop runtime has no flow_units list")
    views = {}
    for unit in data["flow_units"]:
        if not isinstance(unit, dict):
            continue
        unit_id = unit.get("flow_unit_id")
        if not isinstance(unit_id, str):
            continue
        gate_state = unit.get("gate_state")
        current = (gate_state.get("gate_id")
                   if isinstance(gate_state, dict) else None)
        history = unit.get("gate_history")
        if not isinstance(history, list):
            history = []
        gates = []
        for record in history:
            gate = record.get("gate") if isinstance(record, dict) else None
            gates.append(str(gate or ""))
        views[unit_id] = {"current_gate": str(current or ""),
                          "history": gates}
    return views


def _review_event_bound_gate(payload) -> str:
    binding = payload.get("loop_binding")
    gate = binding.get("gate") if isinstance(binding, dict) else None
    return str(gate or "")


def _review_event_observed_unit(payload) -> str:
    observed = payload.get("observed_loop")
    unit = observed.get("unit") if isinstance(observed, dict) else None
    return str(unit or "")


def _review_event_line_key(payload, unit_views) -> str:
    """One review event's line — the SINGLE attribution rule (K-05).

    ``payload.loop_binding.gate`` (native binding) first.  Otherwise the
    observed round is attributed by ``payload.observed_loop.attempt``: it
    was the unit's gate-result count when the round was registered
    (``review_record`` writes ``len(gate_history)``; every processed gate
    result appends exactly one ``gate_history`` row carrying its
    ``gate``).  So below today's count it indexes that result record's
    gate (the gate in progress then; the unit may have advanced since),
    equal to the count the unit is still on the same gate.  Anything else
    has no conclusion.  An event with neither a binding nor an observed
    unit belongs to no line and returns ``""`` — it is disclosed as
    unattributed, never silently dropped.  An observed unit that is not in
    today's runtime is likewise that EVENT's own shape (K-06): it returns
    ``""`` and the reader discloses the reason; only a mapping that
    populates ``observed_loop`` but cannot be decided raises ``ValueError``
    (no conclusion).
    """
    payload = payload if isinstance(payload, dict) else {}
    task_id = str(payload.get("task_id") or "")
    gate = _review_event_bound_gate(payload)
    if not gate:
        unit = _review_event_observed_unit(payload)
        if unit:
            view = (unit_views or {}).get(unit)
            if not isinstance(view, dict):
                # K-06: not in the runtime ledger — unattributed (the
                # caller adds the reason), never a no-conclusion stop.
                return ""
            observed = payload.get("observed_loop")
            attempt = (observed.get("attempt")
                       if isinstance(observed, dict) else None)
            if type(attempt) is not int or attempt < 0:
                raise ValueError(
                    "observed_loop.attempt is missing or not a "
                    "non-negative integer ({0!r}) — the round's gate has "
                    "no conclusion".format(attempt))
            history = view.get("history") or []
            if attempt < len(history):
                gate = str(history[attempt] or "")
                source = "gate result"
            elif attempt == len(history):
                gate = str(view.get("current_gate") or "")
                source = "current gate"
            else:
                raise ValueError(
                    "observed_loop.attempt={0} exceeds the unit's {1} gate "
                    "result(s) — the round's gate has no conclusion".format(
                        attempt, len(history)))
            if not gate:
                raise ValueError(
                    "the observed round's {0} carries no gate — no "
                    "conclusion".format(source))
    if not task_id or not gate:
        return ""
    return line_key_for(task_id, gate)


def _review_row_task(item) -> str:
    """One review event's task, taken from its line key when attributed."""
    line_key = item.get("line_key") or ""
    if line_key:
        return _line_key_parts(line_key)[0]
    return str(item.get("task_id") or "")


def _review_event_rows(governance_dir) -> dict:
    """Ledger review events with their line attribution (read-only).

    Returns ``{"rows", "unattributed", "no_conclusion", "ledger_error"}``:

    - ``rows``: every review event with its parsed facts and ``line_key``
      (``""`` when it belongs to no line); ``no_conclusion`` is set on an
      event whose gate cannot be decided.
    - ``unattributed``: ``{task_id, review_id, reason}`` for the events
      that belong to no line (neither loop field, or an observed unit that
      is not in today's runtime — K-06) — disclosed WITH the reason.
    - ``no_conclusion``: ``{task_id: reason}`` — K-06 limits the "no
      conclusion" to the affected task, so one undecidable event no longer
      blanks every task's window (K1R2 备注 2).
    - ``ledger_error``: the review ledger itself cannot be read (the whole
      read has no conclusion).  The key is NOT ``error``: this is a data
      payload consumed by the readers, never a refusal envelope (the CLI
      diagnostics bypass guard stays untouched).

    The runtime gate view is loaded at most once and only when an event
    actually needs the ``observed_loop`` mapping.  The parsed rows are
    shared inside one read-only snapshot pass (``read_health_snapshot``)
    and read fresh outside it.
    """
    from governance_readers import read_health_snapshot

    return read_health_snapshot(
        _read_review_event_rows, Path(governance_dir))


def _read_review_event_rows(governance_dir) -> dict:
    """Build the parsed review events from one ledger read."""
    from checks.loop_receipts import checked_review_ledger

    try:
        ledger = checked_review_ledger(Path(governance_dir).parent)
    except (OSError, ValueError) as exc:
        return {"rows": [], "unattributed": [], "no_conclusion": {},
                "ledger_error": "review ledger unreadable: {0}".format(exc)}
    unit_views = None
    runtime_error = None
    rows = []
    unattributed = []
    no_conclusion = {}
    for event in ledger.events:
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        task_id = str(payload.get("task_id") or "")
        round_n = payload.get("round")
        if type(round_n) is not int:
            parsed = _review_round_number(payload.get("review_id"))
            round_n = parsed if parsed is not None else 0
        item = {
            "payload": payload,
            "task_id": task_id,
            "line_key": "",
            "review_id": payload.get("review_id"),
            "round": round_n,
            "verdict": str(payload.get("verdict") or "").strip().upper(),
            "awaiting_user": bool(payload.get("awaiting_user")),
            "seq": event.get("seq") if type(event.get("seq")) is int else 0,
            "timestamp": str(event.get("timestamp") or ""),
            "unattributed_reason": None,
            "no_conclusion": None,
        }
        needs_mapping = (not _review_event_bound_gate(payload)
                         and bool(_review_event_observed_unit(payload)))
        if needs_mapping and unit_views is None and runtime_error is None:
            try:
                unit_views = _runtime_unit_gate_views(governance_dir)
            except ValueError as exc:
                runtime_error = str(exc)
                unit_views = {}
        if needs_mapping:
            unit = _review_event_observed_unit(payload)
            if runtime_error is not None:
                item["no_conclusion"] = runtime_error
            elif unit not in (unit_views or {}):
                item["unattributed_reason"] = (
                    "observed unit {0!r} is not in the loop runtime — the "
                    "round belongs to no line".format(unit))
                unattributed.append({
                    "task_id": task_id, "review_id": item["review_id"],
                    "reason": item["unattributed_reason"]})
            else:
                try:
                    item["line_key"] = _review_event_line_key(
                        payload, unit_views)
                except ValueError as exc:
                    item["no_conclusion"] = str(exc)
        else:
            item["line_key"] = _review_event_line_key(payload, unit_views or {})
            if not item["line_key"]:
                item["unattributed_reason"] = (
                    "no loop binding and no observed unit — the round "
                    "belongs to no line")
                unattributed.append({
                    "task_id": task_id, "review_id": item["review_id"],
                    "reason": item["unattributed_reason"]})
        if item["no_conclusion"]:
            no_conclusion.setdefault(task_id, item["no_conclusion"])
        rows.append(item)
    return {"rows": rows, "unattributed": unattributed,
            "no_conclusion": no_conclusion, "ledger_error": None}


def _review_line_events(governance_dir, task_id, gate, *, rows=None) -> list:
    """Read the ledger's review rounds for one line (task+gate).

    ``rows`` is the shared :func:`_review_event_rows` result (status reads
    the ledger once and reuses it).  A task whose rounds have no
    conclusion raises ``ValueError`` with the actual reason (runtime
    unreadable / undecidable observed gate).
    """
    data = rows if rows is not None else _review_event_rows(governance_dir)
    if data.get("ledger_error"):
        raise ValueError(data["ledger_error"])
    reason = (data.get("no_conclusion") or {}).get(str(task_id))
    if reason:
        raise ValueError(reason)
    wanted = line_key_for(task_id, gate) if gate else None
    result = []
    for item in data.get("rows") or []:
        if item.get("no_conclusion"):
            continue
        if wanted is not None:
            if item["line_key"] != wanted:
                continue
        elif _review_row_task(item) != str(task_id):
            continue
        result.append({
            "review_id": item.get("review_id"),
            "round": item.get("round") or 0,
            "verdict": item.get("verdict") or "",
            "awaiting_user": bool(item.get("awaiting_user")),
            "seq": item.get("seq") or 0,
        })
    result.sort(key=lambda item: (item["round"], item["seq"]))
    return result


def line_review_coverage(governance_dir, task_id, *, rows=None) -> dict:
    """K1R 必改 4 — how many of the task's review rounds reached a line.

    Returns ``{"available": True, "attributed_rounds", "unattributed_rounds",
    "unattributed_reasons", "lines"}``: the attributed/unattributed counts
    (the reasons are disclosed, never dropped) and every line the ledger
    attributes a round to.  An unreadable review ledger, an unreadable loop
    runtime or a task whose gate attribution has no conclusion is
    ``{"available": False, "reason"}`` — no conclusion, not "no rounds".
    """
    data = rows if rows is not None else _review_event_rows(governance_dir)
    if data.get("ledger_error"):
        return {"available": False, "reason": data["ledger_error"]}
    reason = (data.get("no_conclusion") or {}).get(str(task_id))
    if reason:
        return {"available": False,
                "reason": "review rounds have no conclusion: {0}".format(reason)}
    attributed = 0
    unattributed = 0
    reasons = []
    lines = set()
    for item in data.get("rows") or []:
        if item.get("no_conclusion"):
            continue
        if _review_row_task(item) != str(task_id):
            continue
        if not str(item.get("review_id") or "").strip():
            continue
        if item["line_key"]:
            attributed += 1
            lines.add(item["line_key"])
        else:
            unattributed += 1
            reason = item.get("unattributed_reason") or (
                "no loop binding and no observed unit — the round belongs "
                "to no line")
            if reason not in reasons:
                reasons.append(reason)
    return {"available": True,
            "attributed_rounds": attributed,
            "unattributed_rounds": unattributed,
            "unattributed_reasons": reasons,
            "lines": sorted(lines)}


def _latest_line_trigger_round(line_paths, *, artifact_path=None) -> int | None:
    latest = None
    if line_paths is None:
        line_paths = []
    elif isinstance(line_paths, tuple):
        line_paths = list(line_paths)
    elif not isinstance(line_paths, list):
        line_paths = goal_field_checked(
            line_paths, "line_paths", "list", artifact_path=artifact_path)
    for index, record in enumerate(line_paths):
        record = goal_field_checked(
            record, "line_paths[{0}]".format(index), "dict",
            artifact_path=artifact_path)
        trigger_review = goal_field_optional_str(
            record, "trigger_review",
            "line_paths[{0}].trigger_review".format(index),
            artifact_path=artifact_path)
        parsed = _review_round_number(trigger_review)
        if parsed is not None and (latest is None or parsed > latest):
            latest = parsed
    return latest


def review_path_window(task_id, gate, *, governance_dir, line_paths=(),
                       before_round=None, max_rounds=None, rows=None) -> dict:
    """FIX-690 §3.7 — one review path window's rework count (shared).

    The window starts after the later of the latest line path record's
    ``trigger_review`` and the latest pass round; within it every
    NEEDS_CHANGE counts, a pass resets the count, and a NEEDS_CHANGE whose
    entering count already reached M, or a BLOCKED round without
    ``awaiting_user``, is a limit round.  A ledger that cannot be read is
    reported as ``no_conclusion`` — separate from "no limit round" (N-32);
    the detail names the ACTUAL reason (ledger, runtime or gate
    attribution), not always "review ledger unreadable".
    """
    limit = _review_segment_limit() if max_rounds is None else int(max_rounds)
    try:
        events = _review_line_events(governance_dir, task_id, gate, rows=rows)
    except (OSError, ValueError) as exc:
        message = str(exc)
        if message.startswith("review ledger unreadable"):
            detail = message
        else:
            detail = ("review rounds have no conclusion for {0}: {1}"
                      .format(line_key_for(task_id, gate), message))
        return {"ok": False, "result": "no_conclusion", "detail": detail}
    if before_round is not None:
        events = [event for event in events
                  if event["round"] < int(before_round)]
    start = _latest_line_trigger_round(line_paths)
    nc = 0
    latest_limit = None
    accepted_round = None
    rows = []
    for event in events:
        if start is not None and event["round"] <= start:
            continue
        verdict = event["verdict"]
        if verdict in ("APPROVED", "APPROVED_WITH_NOTES"):
            nc = 0
            start = event["round"]
            accepted_round = event["round"]
            latest_limit = None
            rows.append({**event, "window_nc": nc, "limit": False})
            continue
        is_limit = False
        if verdict == "NEEDS_CHANGE":
            nc += 1
            is_limit = nc > limit
        elif verdict == "BLOCKED" and not event["awaiting_user"]:
            is_limit = True
        if is_limit:
            latest_limit = event
        rows.append({**event, "window_nc": nc, "limit": is_limit})
    return {"ok": True, "events": rows, "window_start": start, "nc": nc,
            "limit": limit, "latest_limit": latest_limit,
            "accepted_round": accepted_round}


def reconcile_line_markers(artifact, line_key, *, governance_dir,
                           write=True, max_rounds=None, rows=None) -> dict:
    """FIX-690 §1.2 step 8 — bring the line markers in line with the ledger.

    (a) a pass after the last line path record archives ``line_paths`` and
    clears the index/pending; (b) the latest limit round after that point
    writes or refreshes ``line_pending`` (the trigger review and id follow
    the newest limit round).  ``line_parked`` is never cleared here — only
    a new-information re-registration clears it.  An unreadable ledger
    writes nothing and returns ``no_conclusion``.
    """
    path_state = _as_path_state(artifact)
    task_id, gate = _line_key_parts(line_key)
    if not task_id or not gate:
        return {"ok": False, "result": "no_conclusion",
                "detail": "invalid line_key: {0!r}".format(line_key)}
    line_paths_map = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths", default={})
    line_paths = list(goal_field_list(
        line_paths_map, line_key,
        "path_state.line_paths[{0!r}]".format(line_key), default=[]))
    window = review_path_window(
        task_id, gate, governance_dir=governance_dir, line_paths=line_paths,
        max_rounds=max_rounds, rows=rows)
    if not window.get("ok"):
        return {"ok": False, "result": "no_conclusion",
                "detail": window.get("detail", "")}
    accepted = window.get("accepted_round") is not None
    latest = window.get("latest_limit")
    pending = _goal_path_line_pending(path_state)
    path_state["line_pending"] = pending
    index = goal_field_dict(
        path_state, "line_switch_index", "path_state.line_switch_index",
        default={})
    path_state["line_switch_index"] = index
    archived = False
    refreshed = False
    if write:
        # (a) A pass after the last line path record archives that segment.
        # Only a non-empty segment is archived — a re-run after the archive
        # must not clear the pass-window's pending marker again.  With an
        # empty segment, a pass that is NEWER than the pending marker still
        # invalidates it (the marker predates the pass).
        if line_paths and accepted:
            history_map = goal_field_dict(
                path_state, "line_path_history",
                "path_state.line_path_history", default={})
            history = goal_field_list(
                history_map, line_key,
                "path_state.line_path_history[{0!r}]".format(line_key),
                default=[])
            history_map[line_key] = history
            path_state["line_path_history"] = history_map
            history.extend(line_paths)
            line_paths_map = goal_field_dict(
                path_state, "line_paths", "path_state.line_paths", default={})
            line_paths_map[line_key] = []
            path_state["line_paths"] = line_paths_map
            index[line_key] = 0
            archived = True
            pending.pop(line_key, None)
        elif accepted:
            entry = pending.get(line_key)
            if isinstance(entry, dict):
                entry = goal_field_dict(
                    pending, line_key,
                    "path_state.line_pending[{0!r}]".format(line_key))
                entry_review = goal_field_optional_str(
                    entry, "trigger_review",
                    "path_state.line_pending[{0!r}].trigger_review".format(
                        line_key))
            else:
                entry_review = None
            entry_round = _review_round_number(entry_review)
            if entry_round is not None \
                    and entry_round < window["accepted_round"]:
                pending.pop(line_key, None)
                index[line_key] = 0
        line_parked_map = goal_field_dict(
            path_state, "line_parked", "path_state.line_parked", default={})
        if latest is not None and line_key not in line_parked_map:
            entry = pending.get(line_key)
            if not isinstance(entry, dict):
                entry = {"trigger_id": os.urandom(6).hex()}
                pending[line_key] = entry
            entry_review = goal_field_optional_str(
                entry, "trigger_review",
                "path_state.line_pending[{0!r}].trigger_review".format(
                    line_key))
            if entry_review != latest["review_id"]:
                if entry_review:
                    entry["trigger_id"] = os.urandom(6).hex()
                entry.update({
                    "trigger_review": latest["review_id"],
                    "trigger_source": LINE_TRIGGER_SOURCE,
                    "path_window": {
                        "trigger_review": window.get("window_start"),
                        "nc": window.get("nc"),
                    },
                    "refreshed_at": _now_iso(),
                })
                refreshed = True
    entry = pending.get(line_key) or {}
    trigger_id_value = None
    trigger_id_error = ""
    if isinstance(entry, dict):
        try:
            trigger_id_value = goal_field_optional_str(
                entry, "trigger_id",
                "path_state.line_pending[{0!r}].trigger_id".format(line_key))
        except GoalFieldError as exc:
            trigger_id_error = str(exc)
    result = {
        "ok": True,
        "result": "pending" if latest is not None else (
            "accepted" if accepted else "no_limit"),
        "archived": archived,
        "refreshed": refreshed,
        "trigger_review": latest["review_id"] if latest is not None else None,
        "trigger_id": trigger_id_value,
        "accepted_round": window.get("accepted_round"),
        "window": {"start": window.get("window_start"), "nc": window.get("nc"),
                   "limit": window.get("limit")},
    }
    if trigger_id_error:
        result["field_error"] = trigger_id_error
    return result


def _line_switch_accepted(artifact, line_key, *, governance_dir) -> dict:
    """FIX-690 §1.2 step 4/§3.1 — a pass only re-runs the reconciler."""
    return reconcile_line_markers(artifact, line_key,
                                  governance_dir=governance_dir, write=True)


def _goal_state_dir(governance_dir, state_dir=None) -> Path:
    return (Path(state_dir) if state_dir is not None
            else Path(governance_dir) / STATE_DIR_NAME)


_GOAL_FIELD_UNSET = object()


class GoalFieldError(ValueError):
    """A consumed goal-artifact field is missing or has the wrong type."""

    def __init__(self, field, message, *, artifact_path=None):
        self.field = str(field)
        self.artifact_path = str(artifact_path or "<goal-artifact>")
        self.reason = str(message)
        self.detail = ("goal artifact field invalid: {0} ({1}: {2})".format(
            self.artifact_path, self.field, self.reason))
        super().__init__(self.detail)


def _goal_field_label(artifact_path):
    return str(artifact_path or "<goal-artifact>")


def _goal_field_read(container, key, field, artifact_path, default):
    if not isinstance(container, dict):
        raise GoalFieldError(
            field, "container must be an object, got {0}".format(
                type(container).__name__), artifact_path=artifact_path)
    if key not in container:
        if default is _GOAL_FIELD_UNSET:
            raise GoalFieldError(field, "is missing",
                                 artifact_path=artifact_path)
        return default
    return container[key]


def goal_field_checked(value, field, kind, *, artifact_path=None,
                       nullable=False):
    """Type-check one raw value, failing closed with file+field location."""
    path = _goal_field_label(artifact_path)
    if value is None:
        if nullable:
            return None
        raise GoalFieldError(field, "must not be null",
                             artifact_path=path)
    checks = {
        "str": isinstance(value, str),
        "bool": type(value) is bool,
        "int": type(value) is int,
        "dict": isinstance(value, dict),
        "list": isinstance(value, list),
    }
    if kind not in checks:
        raise GoalFieldError(field, "unsupported field kind {0!r}".format(kind),
                             artifact_path=path)
    if not checks[kind]:
        labels = {"str": "a string", "bool": "a boolean", "int": "an integer",
                  "dict": "an object", "list": "an array"}
        raise GoalFieldError(
            field, "must be {0}, got {1}".format(
                labels[kind], type(value).__name__), artifact_path=path)
    if kind == "str":
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise GoalFieldError(
                field, "must not contain an unpaired surrogate",
                artifact_path=path)
    return value


def goal_field_str(container, key, field, *, artifact_path=None,
                   default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, "str", artifact_path=artifact_path)


def goal_field_bool(container, key, field, *, artifact_path=None,
                    default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, "bool", artifact_path=artifact_path)


def goal_field_int(container, key, field, *, artifact_path=None,
                   default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, "int", artifact_path=artifact_path)


def _goal_finite_number_ok(value, *, nonnegative=False):
    if type(value) not in (int, float):
        return False
    try:
        if not math.isfinite(float(value)):
            return False
    except (OverflowError, ValueError):
        return False
    return not (nonnegative and value < 0)


def goal_field_number(container, key, field, *, artifact_path=None,
                      default=_GOAL_FIELD_UNSET, nonnegative=True):
    """Typed finite number read: no bool, no string coercion, no ``or 0``."""
    value = _goal_field_read(container, key, field, artifact_path, default)
    if not _goal_finite_number_ok(value, nonnegative=nonnegative):
        raise GoalFieldError(
            field, "must be a finite {0}number, got {1}".format(
                "non-negative " if nonnegative else "", repr(value)),
            artifact_path=artifact_path)
    return value


def goal_field_dict(container, key, field, *, artifact_path=None,
                    default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, "dict", artifact_path=artifact_path)


def goal_field_list(container, key, field, *, artifact_path=None,
                    default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, "list", artifact_path=artifact_path)


def goal_field_nullable(container, key, field, *, kind="str",
                        artifact_path=None, default=_GOAL_FIELD_UNSET):
    value = _goal_field_read(container, key, field, artifact_path, default)
    return goal_field_checked(value, field, kind, artifact_path=artifact_path,
                              nullable=True)


def goal_field_optional_str(container, key, field, *, artifact_path=None,
                            default=None):
    if not isinstance(container, dict):
        raise GoalFieldError(
            field, "container must be an object, got {0}".format(
                type(container).__name__), artifact_path=artifact_path)
    if key not in container:
        return default
    return goal_field_checked(container[key], field, "str",
                              artifact_path=artifact_path)


def goal_parse_time(value):
    """Parse the goal-bridge producer and legal historical timestamp forms.

    The producer ``_now_iso`` writes local naive ``YYYY-MM-DDTHH:MM:SS``;
    historical samples include timezone offsets (``+00:00``/``Z``) and
    fractional precision.  Date-only strings, empty strings and arbitrary
    text are not timestamps for recovery comparison.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or ("T" not in text and " " not in text):
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _goal_local_naive_instants(value):
    """Candidate UTC instants for a naive local goal timestamp.

    Interpret the wall time with the host's local timezone rules at the
    event's own date by calling ``astimezone()`` without an argument (NOT
    ``replace(tzinfo=<offset at read time>)``).  During a DST fall-back
    overlap the two folds yield two distinct instants; during a spring-
    forward gap the wall time does not exist and ``()`` is returned.

    Limitation: naive historical values written by the producer do not
    carry the original producer timezone.  Cross-host readers therefore
    interpret them under the reading host's local rules and cannot claim
    to recover the original absolute instant; ambiguous or nonexistent
    local times fail closed instead of reopening a parked line.
    """
    original = value.replace(tzinfo=None, fold=0)
    instants = []
    for fold in (0, 1):
        try:
            aware = value.replace(fold=fold).astimezone()
            if aware.utcoffset() is None:
                return ()
            roundtrip = aware.astimezone().replace(tzinfo=None, fold=0)
        except (OverflowError, OSError, ValueError):
            return ()
        if roundtrip != original:
            return ()
        utc_value = aware.astimezone(timezone.utc)
        if utc_value not in instants:
            instants.append(utc_value)
    return tuple(instants)


def _goal_time_instants(value, field, *, artifact_path=None):
    if value.tzinfo is not None:
        try:
            return (value.astimezone(timezone.utc),)
        except (OverflowError, OSError, ValueError) as exc:
            raise GoalFieldError(
                field, "timestamp cannot be normalized to UTC: {0}".format(
                    exc), artifact_path=artifact_path)
    instants = _goal_local_naive_instants(value)
    if not instants:
        raise GoalFieldError(
            field, "naive local timestamp does not exist or cannot be "
            "localized in the current host timezone (DST gap/conversion "
            "failure); ordering cannot be proven; naive historical values "
            "do not carry the original producer timezone",
            artifact_path=artifact_path)
    return instants


def goal_compare_times(earlier, later, *, earlier_field, later_field,
                       artifact_path=None):
    """Compare two goal-bridge timestamps, failing closed with locations.

    Returns 1 when ``later`` is after ``earlier``, 0 equal, -1 before.
    Naive producer timestamps are interpreted at the event's own date with
    the host local timezone rules (``astimezone()`` no-argument).  When
    the two mixed-timezone sides cannot be ordered unambiguously — a DST
    fall-back fold or a spring-forward gap — fail closed with the field
    location.  Cross-host limitation: naive historical values do not
    carry their original producer timezone, so a different host timezone
    cannot reconstruct the original absolute instant; ambiguous or
    nonexistent local times never reopen parked lines by guesswork.
    """
    left = goal_parse_time(earlier)
    if left is None:
        raise GoalFieldError(
            earlier_field, "must be a parseable timestamp, got {0!r}".format(
                earlier), artifact_path=artifact_path)
    right = goal_parse_time(later)
    if right is None:
        raise GoalFieldError(
            later_field, "must be a parseable timestamp, got {0!r}".format(
                later), artifact_path=artifact_path)
    left_naive = left.tzinfo is None
    right_naive = right.tzinfo is None
    left_instants = _goal_time_instants(
        left, earlier_field, artifact_path=artifact_path)
    right_instants = _goal_time_instants(
        right, later_field, artifact_path=artifact_path)
    signs = set()
    for left_instant in left_instants:
        for right_instant in right_instants:
            signs.add((right_instant > left_instant)
                      - (right_instant < left_instant))
    if len(signs) != 1:
        ambiguous_field = earlier_field if left_naive else later_field
        raise GoalFieldError(
            ambiguous_field,
            "timestamps cannot be ordered unambiguously: DST fall-back "
            "fold or mixed-timezone overlap gives different orderings; "
            "naive historical values do not carry the original producer "
            "timezone, so recovery cannot be proven",
            artifact_path=artifact_path)
    return signs.pop()


# ── FIX-717 round 11: declarative goal-artifact schema (DEC-665) ───────────
#
# The schema below is the single declaration of every field consumed by
# goal_bridge, review_record, governance_readers, loop_workflow,
# task_line_events and dsh_goal_native (the producer/reader tables in the
# round-11 receipt are generated against this declaration).  Every object
# permits unlisted keys unless the bound-specific validators enforce an exact
# shape; known keys are validated recursively down to the leaves.

_SCHEMA_STR = {"kind": "string"}
_SCHEMA_NULLABLE_STR = {"kind": "nullable_string"}
_SCHEMA_NONNEG_INT = {"kind": "nonnegative_int"}
_SCHEMA_FINITE_NUMBER = {"kind": "finite_number"}
_SCHEMA_NONNEG_FINITE_NUMBER = {"kind": "nonnegative_finite_number"}
_SCHEMA_BOOL = {"kind": "boolean"}


def _schema_enum(*values):
    return {"kind": "enum", "values": list(values)}


def _schema_object(fields=None, *, required=(), allow_extra=True):
    return {
        "kind": "object",
        "fields": dict(fields or {}),
        "required": list(required),
        "allow_extra": bool(allow_extra),
    }


def _schema_map(values, *, key_sample="key"):
    return {"kind": "map", "values": values, "key_sample": key_sample}


def _schema_array(items):
    return {"kind": "array", "items": items}


def _schema_nullable(inner):
    return {"kind": "nullable", "inner": inner}


def _schema_special(name, inner, reason):
    return {
        "kind": "special",
        "name": name,
        "inner": inner,
        "consumer_validated": True,
        "reason": reason,
    }


_SCHEMA_SWITCH_TYPE = _schema_nullable(_schema_enum(*_SWITCH_IDS))
_SCHEMA_BUDGET_SPEC = _schema_object({
    "limit": _SCHEMA_NONNEG_FINITE_NUMBER,
    "warn_ratio": _SCHEMA_NONNEG_FINITE_NUMBER,
    "danger_ratio": _SCHEMA_NONNEG_FINITE_NUMBER,
    "source": _schema_nullable(_schema_enum("default", "user")),
})
_SCHEMA_CONSUMPTION_RECORD = _schema_object({
    "used": _SCHEMA_NONNEG_FINITE_NUMBER,
    "limit": _SCHEMA_NONNEG_FINITE_NUMBER,
    "share": _SCHEMA_NONNEG_FINITE_NUMBER,
    "zone": _schema_enum("safe", "warning", "danger"),
    "source": _schema_nullable(_schema_enum("default", "user")),
})
_SCHEMA_UNIT_PROGRESS = _schema_object({
    "gate_count": _SCHEMA_NONNEG_INT,
    "approved_count": _SCHEMA_NONNEG_INT,
    "completed": _SCHEMA_BOOL,
    "review_active": _SCHEMA_BOOL,
    "last_result": _SCHEMA_NULLABLE_STR,
})
_SCHEMA_ACCEPTED_MARKER = _schema_object({
    "delivery_pass": _SCHEMA_BOOL,
    "units": _schema_map(_SCHEMA_UNIT_PROGRESS, key_sample="unit-1"),
})
_SCHEMA_WATERMARK = _schema_object({
    "record_seq": _SCHEMA_NONNEG_INT,
    "rounds_used": _schema_nullable(_SCHEMA_NONNEG_INT),
    "units": _schema_map(_SCHEMA_UNIT_PROGRESS, key_sample="unit-1"),
    "delivery_pass": _SCHEMA_BOOL,
    "no_result_streak": _SCHEMA_NONNEG_INT,
    "usage": _schema_nullable(
        _schema_map(_SCHEMA_NONNEG_FINITE_NUMBER, key_sample="tokens")),
})
_SCHEMA_SCOPE_RULING = _schema_object({
    "decision": _schema_enum(*RULING_DECISIONS),
    "authorized_by": _SCHEMA_NULLABLE_STR,
    "decided_at": _SCHEMA_STR,
    "new_limits": _schema_map(_SCHEMA_NONNEG_FINITE_NUMBER,
                              key_sample="tokens"),
})
_SCHEMA_ROUND_LIMIT_EXTENSION = _schema_object({
    "at": _SCHEMA_STR,
    "path_id": _SCHEMA_NULLABLE_STR,
    "old_max_rounds": _SCHEMA_NONNEG_INT,
    "new_max_rounds": _SCHEMA_NONNEG_INT,
    "rounds_started": _SCHEMA_NONNEG_INT,
    "reason": _SCHEMA_STR,
    "artifact_revision": _schema_nullable(_SCHEMA_NONNEG_INT),
})
_SCHEMA_USED_LINE = _schema_object({
    "used": _schema_nullable(_SCHEMA_NONNEG_FINITE_NUMBER),
    "line": _SCHEMA_NONNEG_FINITE_NUMBER,
})
_SCHEMA_GATE_EVENT = _schema_object({
    "unit_id": _SCHEMA_STR,
    "gate": _SCHEMA_NULLABLE_STR,
    "result": _SCHEMA_NULLABLE_STR,
    "decision": _SCHEMA_NULLABLE_STR,
    "evidence_ref": _SCHEMA_NULLABLE_STR,
})
_SCHEMA_DELIVERY_RECEIPT = _schema_object({
    "path": _SCHEMA_STR,
    "pass": _SCHEMA_BOOL,
    "contract_sha256": _SCHEMA_NULLABLE_STR,
})
_SCHEMA_EVIDENCE_WATERMARK = _schema_object({
    "record_seq": _SCHEMA_NONNEG_INT,
    "rounds_used": _schema_nullable(_SCHEMA_NONNEG_INT),
    "delivery_pass": _SCHEMA_BOOL,
    "no_result_streak": _SCHEMA_NONNEG_INT,
})
_SCHEMA_HANDOFF_EVIDENCE = _schema_object({
    "reason": _SCHEMA_STR,
    "no_result_streak": _SCHEMA_NONNEG_INT,
    "budget": _schema_map(_SCHEMA_USED_LINE, key_sample="tokens"),
    "trigger": _SCHEMA_STR,
    "gate_events": _schema_array(_SCHEMA_GATE_EVENT),
    "delivery_receipt": _SCHEMA_DELIVERY_RECEIPT,
    "progress_watermark": _SCHEMA_EVIDENCE_WATERMARK,
})
_SCHEMA_TRIED_PATH = _schema_object({
    "path_id": _SCHEMA_NULLABLE_STR,
    "switch_type": _SCHEMA_SWITCH_TYPE,
    "idea": _SCHEMA_NULLABLE_STR,
    "accepted_results": _SCHEMA_NONNEG_INT,
    "work_rounds": _SCHEMA_NONNEG_INT,
    "started_at": _SCHEMA_NULLABLE_STR,
    "ended_at": _SCHEMA_NULLABLE_STR,
    "ended_reason": _SCHEMA_NULLABLE_STR,
    "stagnation_evidence": _SCHEMA_NULLABLE_STR,
    "trigger_id": _SCHEMA_NULLABLE_STR,
    "trigger_review": _SCHEMA_NULLABLE_STR,
    "unresolved_findings": _SCHEMA_NULLABLE_STR,
    "recorded_at": _SCHEMA_NULLABLE_STR,
})
_SCHEMA_NEEDS_USER = _schema_object({
    "category": _schema_enum(*_HANDOFF_CATEGORIES),
    "why_user": _SCHEMA_STR,
    "question": _SCHEMA_STR,
})
_SCHEMA_HANDOFF = _schema_object({
    "handoff_id": _SCHEMA_STR,
    "line_key": _SCHEMA_STR,
    "goal_id": _SCHEMA_NULLABLE_STR,
    "task_ref": _SCHEMA_NULLABLE_STR,
    "gate": _SCHEMA_STR,
    "trigger_id": _SCHEMA_STR,
    "trigger_review": _SCHEMA_STR,
    "trigger_source": _SCHEMA_STR,
    "reason": _SCHEMA_NULLABLE_STR,
    "tried_paths": _schema_array(_SCHEMA_TRIED_PATH),
    "unresolved_findings": _SCHEMA_STR,
    "suggested_switch_types": _schema_array(_SCHEMA_STR),
    "resume_condition": _SCHEMA_STR,
    "parked_at": _SCHEMA_STR,
    "accepted_at_park": _schema_nullable(_SCHEMA_ACCEPTED_MARKER),
    "evidence": _SCHEMA_HANDOFF_EVIDENCE,
    "original_intent": _SCHEMA_STR,
    "suggestion": _SCHEMA_STR,
    "needs_user_decision": _schema_nullable(_SCHEMA_NEEDS_USER),
})
_SCHEMA_PENDING_SWITCH = _schema_object({
    "trigger_id": _SCHEMA_STR,
    "reason": _SCHEMA_STR,
    "path_id": _SCHEMA_NULLABLE_STR,
    "advisory_dimensions": _schema_array(_SCHEMA_STR),
    "budget": _schema_map(_SCHEMA_USED_LINE, key_sample="tokens"),
    "triggered_at": _SCHEMA_STR,
    "accepted_at_trigger": _schema_nullable(_SCHEMA_ACCEPTED_MARKER),
})
_SCHEMA_PATH_RECORD = _schema_object({
    "path_id": _SCHEMA_STR,
    "switch_type": _SCHEMA_SWITCH_TYPE,
    "idea": _SCHEMA_STR,
    "stagnation_evidence": _SCHEMA_STR,
    "unresolved_findings": _SCHEMA_STR,
    "attempted_paths": _schema_array(_SCHEMA_STR),
    "trigger_reason": _SCHEMA_NULLABLE_STR,
    "trigger_id": _SCHEMA_NULLABLE_STR,
    "trigger_review": _SCHEMA_STR,
    "recorded_at": _SCHEMA_STR,
    "started_at": _SCHEMA_STR,
    "ended_at": _SCHEMA_NULLABLE_STR,
    "ended_reason": _SCHEMA_NULLABLE_STR,
    "reopened_at": _SCHEMA_NULLABLE_STR,
    "work_rounds": _SCHEMA_NONNEG_INT,
    "accepted_results": _SCHEMA_NONNEG_INT,
    "budget_triggered": _schema_map(_SCHEMA_BOOL, key_sample="tokens"),
    "path_start_usage": _schema_map(_SCHEMA_NONNEG_FINITE_NUMBER,
                                    key_sample="tokens"),
    "budget_allowance": _schema_map(_SCHEMA_NONNEG_FINITE_NUMBER,
                                    key_sample="tokens"),
    "budget_lines": _schema_map(_SCHEMA_NONNEG_FINITE_NUMBER,
                                key_sample="tokens"),
    "round_limit_extensions": _schema_array(_SCHEMA_ROUND_LIMIT_EXTENSION),
})
_SCHEMA_LINE_PATH_RECORD = _schema_object({
    "path_id": _SCHEMA_STR,
    "line_key": _SCHEMA_STR,
    "switch_type": _SCHEMA_SWITCH_TYPE,
    "idea": _SCHEMA_STR,
    "stagnation_evidence": _SCHEMA_STR,
    "unresolved_findings": _SCHEMA_STR,
    "attempted_paths": _schema_array(_SCHEMA_STR),
    "trigger_reason": _SCHEMA_NULLABLE_STR,
    "trigger_id": _SCHEMA_STR,
    "trigger_review": _SCHEMA_STR,
    "recorded_at": _SCHEMA_STR,
})
_SCHEMA_LINE_PENDING_ENTRY = _schema_object({
    "trigger_id": _SCHEMA_STR,
    "trigger_review": _SCHEMA_STR,
    "trigger_source": _SCHEMA_STR,
    "unresolved_findings": _SCHEMA_STR,
    # path_window is consumed only as a nullable object; its inner keys are
    # producer disclosure, not read by any artifact consumer.
    "path_window": _schema_nullable(_schema_object({})),
})
_SCHEMA_LINE_PARKED_ENTRY = _schema_object({
    "trigger_id": _SCHEMA_STR,
    "trigger_review": _SCHEMA_STR,
    "parked_at": _SCHEMA_STR,
    "handoff": _SCHEMA_HANDOFF,
})
_SCHEMA_REFUSAL_RECORD = _schema_object({
    "kind": _SCHEMA_STR,
    "state": _SCHEMA_STR,
    "at": _SCHEMA_STR,
})
_SCHEMA_TRANSITION_RECORD = _schema_object({
    "from": _SCHEMA_STR,
    "to": _SCHEMA_STR,
    "trigger": _SCHEMA_STR,
    "at": _SCHEMA_STR,
    "note": _SCHEMA_STR,
    "rules_version_changed": _SCHEMA_BOOL,
    "line_key": _SCHEMA_STR,
    "trigger_id": _SCHEMA_STR,
    "trigger_review": _SCHEMA_STR,
    "line_switch_index": _SCHEMA_NONNEG_INT,
})
_SCHEMA_UNAUTHORIZED_RECORD = _schema_object({
    "kind": _SCHEMA_STR,
    "state": _SCHEMA_STR,
    "at": _SCHEMA_STR,
    "in_flight": _SCHEMA_BOOL,
    "decision": _SCHEMA_STR,
})
_SCHEMA_OBLIGATION_RECORD = _schema_object({
    "obligation_id": _SCHEMA_STR,
})
_SCHEMA_LEDGER = _schema_object({
    "available": _SCHEMA_BOOL,
    "note": _SCHEMA_STR,
    "events_lines": _schema_nullable(_SCHEMA_NONNEG_INT),
    "last_seq": _schema_nullable(_SCHEMA_NONNEG_INT),
    "integrity_ok": _schema_nullable(_SCHEMA_BOOL),
    "open_recheck_obligations": _schema_nullable(_SCHEMA_NONNEG_INT),
    "open_recheck_obligation_keys": _schema_array(_SCHEMA_STR),
})
_SCHEMA_TREE_STOP = _schema_object({
    "id": _SCHEMA_STR,
    "revision": _SCHEMA_NONNEG_INT,
    "status": _schema_enum("PENDING", "SETTLED", "INCOMPLETE"),
    "dimensions": _schema_array(_schema_enum("tokens", "wall_clock")),
    "observation": _schema_object({
        "sessions": _SCHEMA_NONNEG_INT,
        "open_steps": _SCHEMA_NONNEG_INT,
        "missing_sessions": _SCHEMA_NONNEG_INT,
        "missing_usage": _SCHEMA_NONNEG_INT,
        "flush_failures": _SCHEMA_NONNEG_INT,
    }),
    "resumed_revision": _SCHEMA_NONNEG_INT,
})
_SCHEMA_NATIVE_DSH = _schema_object({
    "session_id": _SCHEMA_STR,
    "revision": _SCHEMA_NONNEG_INT,
    "profile_sha256": _SCHEMA_STR,
})
_SCHEMA_DIRECT_WORK = _schema_object({
    "work_package_id": _SCHEMA_STR,
    "criterion_id": _SCHEMA_STR,
    "preflight_receipt_sha256": _SCHEMA_STR,
})
_SCHEMA_PATH_STATE = _schema_object({
    "current_path_id": _SCHEMA_STR,
    "paths": _schema_array(_SCHEMA_PATH_RECORD),
    "consecutive_empty_paths": _SCHEMA_NONNEG_INT,
    "path_has_accepted": _SCHEMA_BOOL,
    "switch_pending": _SCHEMA_BOOL,
    "pending_switch": _schema_nullable(_SCHEMA_PENDING_SWITCH),
    "parked": _SCHEMA_BOOL,
    "handoff": _schema_nullable(_SCHEMA_HANDOFF),
    "handoff_history": _schema_array(_SCHEMA_HANDOFF),
    "refusals": _SCHEMA_NONNEG_INT,
    "refusal_history": _schema_array(_SCHEMA_REFUSAL_RECORD),
    "round_limit_extensions": _schema_array(_SCHEMA_ROUND_LIMIT_EXTENSION),
    "last_recovery_revision": _SCHEMA_NONNEG_INT,
    "empty_segment_path_ids": _schema_array(_SCHEMA_STR),
    "line_paths": _schema_map(_schema_array(_SCHEMA_LINE_PATH_RECORD),
                              key_sample="line-key"),
    "line_path_history": _schema_map(_schema_array(_SCHEMA_LINE_PATH_RECORD),
                                     key_sample="line-key"),
    "line_pending": _schema_special(
        "line_pending",
        _schema_nullable(_schema_map(_SCHEMA_LINE_PENDING_ENTRY,
                                     key_sample="line-key")),
        "historical nullable/malformed markers remain consumer-validated: "
        "explicit null is an empty collection and a non-object marker is "
        "unverified, never a fatal load rejection"),
    "line_parked": _schema_map(_SCHEMA_LINE_PARKED_ENTRY,
                               key_sample="line-key"),
    "line_switch_index": _schema_map(_SCHEMA_NONNEG_INT,
                                     key_sample="line-key"),
})
_GOAL_ARTIFACT_SCHEMA = _schema_object({
    "schema_version": _SCHEMA_NONNEG_INT,
    "goal_id": _SCHEMA_STR,
    "task_ref": _SCHEMA_STR,
    "state": _schema_enum(*STATES),
    "revision": _schema_nullable(_SCHEMA_NONNEG_INT),
    "rules_version": _SCHEMA_STR,
    "original_intent": _SCHEMA_STR,
    "intent_sha256": _SCHEMA_STR,
    "contract_sha256": _SCHEMA_STR,
    "created_at": _SCHEMA_STR,
    "updated_at": _SCHEMA_STR,
    "checkpoint_materialized": _SCHEMA_BOOL,
    "budget_config": _schema_map(_SCHEMA_BUDGET_SPEC, key_sample="tokens"),
    "budget_consumption": _schema_map(_SCHEMA_CONSUMPTION_RECORD,
                                      key_sample="tokens"),
    "ledger": _SCHEMA_LEDGER,
    "obligations": _schema_array(_SCHEMA_OBLIGATION_RECORD),
    "scope_ruling": _schema_nullable(_SCHEMA_SCOPE_RULING),
    "scope_ruling_history": _schema_array(_SCHEMA_SCOPE_RULING),
    "transition_history": _schema_array(_SCHEMA_TRANSITION_RECORD),
    "unauthorized_attempts": _schema_array(_SCHEMA_UNAUTHORIZED_RECORD),
    "progress_watermark": _schema_nullable(_SCHEMA_WATERMARK),
    "tree_stop": _schema_nullable(_SCHEMA_TREE_STOP),
    "path_state": _SCHEMA_PATH_STATE,
    "native_dsh": _SCHEMA_NATIVE_DSH,
    "direct_work": _SCHEMA_DIRECT_WORK,
    "usage_source": _schema_map(_SCHEMA_STR, key_sample="tokens"),
})


def _schema_type_name(value):
    return type(value).__name__


def _schema_sample(value):
    """Bounded, total value sample for schema diagnostics.

    Python refuses ``repr``/``str`` for integers above the int-to-str digit
    limit; describe such integers by bit length instead so a leaf problem
    keeps its field path and a bounded message instead of collapsing to the
    root through an exception.  Other samples are capped for the same
    reason.
    """
    if type(value) is int:
        try:
            text = str(value)
        except (ValueError, OverflowError):
            return "<int with {0} bits>".format(value.bit_length())
        if len(text) > 80:
            return "<int with {0} bits>".format(value.bit_length())
        return text
    try:
        text = repr(value)
    except (ValueError, OverflowError, TypeError, RecursionError):
        return "<{0}>".format(_schema_type_name(value))
    if len(text) > 80:
        return text[:80] + "...(truncated)"
    return text


def _schema_finite_number_ok(value, *, nonnegative):
    if type(value) not in (int, float):
        return False
    try:
        if not math.isfinite(float(value)):
            return False
    except (OverflowError, ValueError):
        return False
    if nonnegative and value < 0:
        return False
    return True


def _schema_value_problem(value, schema, field):
    """Recursive, total schema validator: ``(field, reason)`` or ``None``."""
    if not isinstance(schema, dict):
        return field or "$", "schema node is not an object"
    kind = schema.get("kind")
    if kind == "nullable":
        if value is None:
            return None
        return _schema_value_problem(value, schema.get("inner"), field)
    if kind == "special":
        # Consumer-validated compatibility subtree (line_pending); the
        # schema still declares its inner fields for the mechanical tables.
        return None
    if kind == "string":
        if not isinstance(value, str):
            return field, "must be a string, got {0}".format(
                _schema_type_name(value))
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return field, "must not contain an unpaired surrogate"
        return None
    if kind == "nullable_string":
        if value is None:
            return None
        if not isinstance(value, str):
            return field, "must be a string or null, got {0}".format(
                _schema_type_name(value))
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return field, "must not contain an unpaired surrogate"
        return None
    if kind == "nonnegative_int":
        if type(value) is not int or value < 0:
            return field, "must be a non-negative integer, got {0}".format(
                _schema_sample(value))
        return None
    if kind == "finite_number":
        if not _schema_finite_number_ok(value, nonnegative=False):
            return field, "must be a finite number, got {0}".format(
                _schema_sample(value))
        return None
    if kind == "nonnegative_finite_number":
        if not _schema_finite_number_ok(value, nonnegative=True):
            return field, (
                "must be a finite non-negative number, got {0}".format(
                    _schema_sample(value)))
        return None
    if kind == "boolean":
        if type(value) is not bool:
            return field, "must be a boolean, got {0}".format(
                _schema_type_name(value))
        return None
    if kind == "enum":
        values = schema.get("values") or ()
        if not isinstance(value, str) or value not in values:
            return field, "must be one of {0}, got {1}".format(
                list(values), _schema_sample(value))
        return None
    if kind == "object":
        if not isinstance(value, dict):
            return field or "$", "must be an object, got {0}".format(
                _schema_type_name(value))
        fields = schema.get("fields") or {}
        for name in schema.get("required") or ():
            if name not in value:
                child = (field + "." + name) if field else name
                return child, "is required"
        for name, child_schema in fields.items():
            if name not in value:
                continue
            child = (field + "." + name) if field else name
            problem = _schema_value_problem(
                value[name], child_schema, child)
            if problem is not None:
                return problem
        return None
    if kind == "map":
        if not isinstance(value, dict):
            return field or "$", "must be an object, got {0}".format(
                _schema_type_name(value))
        for key in value:
            if not isinstance(key, str):
                return field or "$", "map key must be a string, got {0}".format(
                    _schema_sample(key))
        for key, item in value.items():
            child = "{0}[{1!r}]".format(field, key)
            problem = _schema_value_problem(
                item, schema.get("values"), child)
            if problem is not None:
                return problem
        return None
    if kind == "array":
        if not isinstance(value, list):
            return field or "$", "must be an array, got {0}".format(
                _schema_type_name(value))
        item_schema = schema.get("items")
        for index, item in enumerate(value):
            child = "{0}[{1}]".format(field, index)
            problem = _schema_value_problem(item, item_schema, child)
            if problem is not None:
                return problem
        return None
    return field or "$", "unsupported schema kind {0!r}".format(kind)


def _schema_problem(data, schema=None):
    """Total schema validator: never raises for arbitrary nested values."""
    schema = _GOAL_ARTIFACT_SCHEMA if schema is None else schema
    try:
        return _schema_value_problem(data, schema, "")
    except RecursionError:
        return "$", "value nesting is too deep to validate"
    except (OverflowError, ValueError, TypeError, UnicodeError) as exc:
        return "$", "value cannot be validated: {0}: {1}".format(
            type(exc).__name__, exc)


def _goal_artifact_special_problem(data):
    """Rules outside the leaf schema, kept explicit with their reasons."""
    # Ordinary historical artifacts may carry revision: null (display and
    # usage-only records); every artifact rejects a negative revision, and
    # a native-bound artifact requires an explicit non-negative integer.
    bound_identity = any(
        key in data for key in (*_INTENT_FIELDS, "native_dsh",
                                "tree_stop", "direct_work"))
    if bound_identity:
        if "revision" not in data:
            return ("revision",
                    "is required and must be a non-negative integer for a "
                    "native-bound goal artifact")
        if data.get("revision") is None:
            return ("revision",
                    "must be a non-negative integer for a native-bound "
                    "goal artifact, got None")
    return None


def _goal_artifact_shape_problem(data):
    """Declarative raw-shape gate for every consumed artifact field.

    Returns ``(field, problem)`` or ``None``.  The validator is total: for
    any JSON-like value (arbitrary depth/types, huge integers, NaN or
    Infinity, empty strings and lone surrogates) it returns a located
    problem or ``None`` and never raises an exception.
    """
    if not isinstance(data, dict):
        return ("$", "must be an object, got {0}".format(
            _schema_type_name(data)))
    problem = _schema_problem(data)
    if problem is not None:
        return problem
    return _goal_artifact_special_problem(data)


def _goal_path_line_pending(path_state, *, artifact_path=None):
    """Read ``line_pending`` with the documented explicit-null compatibility.

    Missing and explicit null both mean an empty collection (the legacy
    marker reader's historical value); any other non-object value fails
    closed with its field location.
    """
    value = goal_field_nullable(
        path_state, "line_pending", "path_state.line_pending",
        kind="dict", artifact_path=artifact_path, default=None)
    return value if value is not None else {}


def _goal_artifact_shape_error(data, path_text):
    """Return the structured shape refusal for a raw artifact, or None."""
    problem = _goal_artifact_shape_problem(data)
    if problem is None:
        return None
    field, message = problem
    return _error(
        CODE_SCHEMA_VIOLATION,
        "goal artifact shape invalid: {0} ({1}: {2})".format(
            path_text, field, message))


def _read_goal_artifact_files(base):
    """Read and parse every goal artifact file once for one read-only pass.

    Returns ``(directory_absent, enumeration_failure, entries)`` where
    ``entries`` holds ``(path, parsed_data, parse_exception)`` in sorted
    file-name order.  Per-task binding, classification and shape validation
    stay in :func:`_scan_task_artifacts`; only the directory enumeration and
    JSON parse are shared inside one status pass.
    """
    try:
        with os.scandir(base) as found:
            names = sorted(
                entry.name for entry in found
                if fnmatch.fnmatch(entry.name, "*.json"))
    except FileNotFoundError:
        return True, None, []
    except OSError as exc:
        detail = ("cannot enumerate goal-bridge state directory {0}: {1}"
                  .format(base, exc))
        return False, (base, ValueError(detail), "", "enumeration"), []
    entries = []
    for name in names:
        path = base / name
        try:
            entries.append((path, json.loads(
                path.read_text(encoding="utf-8")), None))
        except (OSError, UnicodeDecodeError, ValueError,
                RecursionError) as exc:
            entries.append((path, None, exc))
    return False, None, entries


def _scan_task_artifacts(governance_dir, task_id, *, state_dir=None):
    """Shared goal-artifact reader for every task-bound line judgment.

    Enumerates ``*.json`` with the platform's path matching rules
    (Windows matches case variants, POSIX is case-sensitive), parses and
    validates every artifact bound to ``task_ref == task_id``, and returns
    an explicit classification: ``directory_absent`` / ``no_match`` /
    ``enumeration_failed`` / ``parse_failed`` / ``shape_invalid`` / ``ok``.
    ``artifacts`` holds the valid task-bound ``(path, data)`` pairs in all
    states (consumers filter RUNNING/parked); ``unreadable`` holds one
    entry per parse/shape/enumeration failure with file and field detail,
    plus a file-level diagnostic for a skipped artifact whose ``task_ref``
    is present but not a string (it cannot bind to any task).

    Maintenance note (N6-02): this private function name is coupled to the
    frozen exemption fingerprint in
    ``test_cli_diagnostics.RendererBypassGuardTest.EXEMPT_SITES``
    (``goal_bridge.py``, ``_scan_task_artifacts``, ordinals 1/2).  The
    exemption covers only the two ``unreadable`` disclosure entries
    (``path`` / ``error`` diagnostics, not a refusal payload); the guard
    still refuses separately with its own structured refusal.  Renaming or
    extracting this function changes that fingerprint.  Future guard
    maintenance must compare the real diagnostic exits per principle P11
    rather than merely updating the digest.
    """
    base = _goal_state_dir(governance_dir, state_dir)
    scan = {
        "status": "no_match",
        "directory": str(base),
        "artifacts": [],
        "unreadable": [],
        "detail": "",
        "path": "",
        "field": "",
    }
    raw_failures = []
    from governance_readers import read_health_snapshot
    directory_absent, enumeration_failure, file_entries = \
        read_health_snapshot(_read_goal_artifact_files, Path(base))
    if directory_absent:
        scan["status"] = "directory_absent"
        scan["detail"] = ("goal-bridge state directory does not exist: "
                          "{0}".format(base))
        return scan
    if enumeration_failure is not None:
        raw_failures.append(enumeration_failure)
    else:
        for path, data, parse_exc in file_entries:
            problem = None
            try:
                if parse_exc is not None:
                    raise parse_exc
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                task_ref = data.get("task_ref")
                if not isinstance(task_ref, str) or task_ref != str(task_id):
                    if "task_ref" in data and not isinstance(task_ref, str):
                        raw_failures.append((
                            path,
                            ValueError(
                                "goal artifact skipped: task_ref is not a "
                                "string"),
                            "", "skipped"))
                    continue
                problem = _goal_artifact_shape_problem(data)
                if problem is not None:
                    field, text = problem
                    raise ValueError(
                        "goal artifact shape invalid: {0} ({1}: {2})".format(
                            path, field, text))
            except (OSError, UnicodeDecodeError, ValueError,
                    RecursionError) as exc:
                raw_failures.append((
                    path, exc, problem[0] if problem else "",
                    "shape" if problem else "parse"))
                continue
            scan["artifacts"].append((path, data))
    parse_failures = [item for item in raw_failures if item[3] == "parse"]
    shape_failures = [item for item in raw_failures if item[3] == "shape"]
    enum_failures = [item for item in raw_failures
                     if item[3] == "enumeration"]
    for path, exc, _field, _kind in raw_failures:
        message = str(exc)
        if message != "not a JSON object":
            scan["unreadable"].append(
                {"path": str(path), "error": str(exc)})
        else:
            scan["unreadable"].append(
                {"path": str(path), "error": "not a JSON object"})
    if enum_failures:
        path, exc, _field, _kind = enum_failures[0]
        scan["status"] = "enumeration_failed"
        scan["detail"] = str(exc)
        scan["path"] = str(path)
    elif parse_failures:
        path, exc, _field, _kind = parse_failures[0]
        scan["status"] = "parse_failed"
        scan["detail"] = "goal artifact unreadable: {0} ({1})".format(
            path, exc)
        scan["path"] = str(path)
    elif shape_failures:
        path, exc, field, _kind = shape_failures[0]
        scan["status"] = "shape_invalid"
        scan["detail"] = str(exc)
        scan["path"] = str(path)
        scan["field"] = field
    elif scan["artifacts"]:
        scan["status"] = "ok"
    return scan


def _running_task_artifacts(scan):
    """RUNNING, non-parked artifacts from a validated shared-reader scan."""
    matches = []
    for path, data in scan.get("artifacts") or []:
        path_text = str(path)
        state = goal_field_str(
            data, "state", "state", artifact_path=path_text, default="")
        path_state = goal_field_dict(
            data, "path_state", "path_state", artifact_path=path_text,
            default={})
        parked = goal_field_bool(
            path_state, "parked", "path_state.parked",
            artifact_path=path_text, default=False)
        if state != "RUNNING" or parked:
            continue
        matches.append((path, data))
    return matches


def _pick_task_artifact(matches):
    """Most recently revised artifact wins; ties break on the file name."""
    def key(item):
        path, data = item
        revision = goal_field_nullable(
            data, "revision", "revision", kind="int",
            artifact_path=str(path), default=0)
        return (0 if revision is None else revision, str(path))
    return max(matches, key=key)


def line_path_records(task_id, gate, *, governance_dir,
                      state_dir=None, snapshot=None) -> list:
    """Current line path records from the ONE shared artifact snapshot.

    A non-success scan classification is never folded into "no records":
    unreadable/shape-invalid/enumeration-failed raises ``ValueError`` so the
    caller can emit a no-conclusion window instead of an ok window.
    """
    if snapshot is None:
        snapshot = _scan_task_artifacts(
            governance_dir, task_id, state_dir=state_dir)
    status = snapshot.get("status")
    if status in ("parse_failed", "shape_invalid", "enumeration_failed"):
        raise ValueError(str(snapshot.get("detail")
                             or "goal artifact unreadable"))
    if status not in ("ok", "no_match", "directory_absent"):
        raise ValueError("goal artifact scan failed: {0}".format(status))
    matches = _running_task_artifacts(snapshot)
    if not matches:
        return []
    path, data = _pick_task_artifact(matches)
    path_text = str(path)
    if "path_state" not in data:
        return []
    path_state = goal_field_dict(
        data, "path_state", "path_state", artifact_path=path_text)
    if "line_paths" not in path_state:
        return []
    line_paths = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths",
        artifact_path=path_text)
    line_key = line_key_for(task_id, gate)
    if line_key not in line_paths:
        return []
    records = goal_field_list(
        line_paths, line_key, "path_state.line_paths[{0!r}]".format(line_key),
        artifact_path=path_text)
    for index, record in enumerate(records):
        goal_field_checked(
            record, "path_state.line_paths[{0!r}][{1}]".format(
                line_key, index), "dict", artifact_path=path_text)
    return list(records)


def task_review_pass_dates(governance_dir, task_id):
    """The task's pass review rounds' dates (any line) — the clear fact.

    Returns ``{"ok": True, "dates": [...]}`` or ``{"ok": False, "reason"}``.
    The task-level line is task-scoped, so only the event's own task and
    verdict matter; an event whose GATE has no conclusion still carries a
    decidable verdict and therefore still clears (the gate is the line
    dimension, not the task dimension).
    """
    data = _review_event_rows(governance_dir)
    if data.get("ledger_error"):
        return {"ok": False, "reason": data["ledger_error"]}
    dates = []
    for item in data.get("rows") or []:
        if _review_row_task(item) != str(task_id):
            continue
        if item.get("verdict") in ("APPROVED", "APPROVED_WITH_NOTES"):
            date = str(item.get("timestamp") or "")[:10]
            if len(date) == 10:
                dates.append(date)
    return {"ok": True, "dates": sorted(dates)}


def task_line_state(governance_dir, task_id, *, events=None):
    """The task-level line's consecutive path rows.

    Returns ``{"ok": True, "rows", "count", "used_types", "parked_row",
    "last_pass"}`` or ``{"ok": False, "reason"}``.  ``count`` is the path
    rows with the machine marker after the task's newest pass round DATE;
    rows dated on or before that date belong to the closed segment
    (same-day rows before the pass cannot be ordered by the
    day-granularity EVD date — they do not count, so a stale segment never
    parks the line).  ``parked_row`` is the id of the newest
    ``换路径-停放`` row when no path row follows it.
    """
    if events is None:
        events = task_line_events(governance_dir, task_id)
    if not events.get("ok"):
        return {"ok": False, "reason": events.get("reason")}
    rows = events["rows"]
    passes = task_review_pass_dates(governance_dir, task_id)
    if not passes["ok"]:
        return {"ok": False, "reason": passes["reason"]}
    last_pass = passes["dates"][-1] if passes["dates"] else ""
    # FIX-717 C1: only classified task-level path events count; goal-line
    # records, unmarked rows and field-invalid rows are readable but never
    # counted and never clear the parked state (the same shared calculation
    # feeds every parking consumer).
    window = [row for row in events["task_events"]
              if not last_pass or row["date"] > last_pass]
    parked_row = events.get("parked_row")
    used_types = []
    for row in window:
        marker = row.get("marker") or {}
        switch_type = marker.get("switch_type")
        if switch_type and switch_type not in used_types:
            used_types.append(switch_type)
    return {"ok": True, "rows": rows, "count": len(window),
            "used_types": used_types, "parked_row": parked_row,
            "last_pass": last_pass,
            "last_path_row": window[-1] if window else None}


def _task_path_row_historical(date_text):
    try:
        from checks.review_fuse import PATH_RECORD_EFFECTIVE_DATE as effective
    except Exception:  # noqa: BLE001 — no effective date: disclose only
        effective = None
    if effective is None:
        return True
    text = str(date_text or "").strip()[:10]
    if not text:
        return False
    try:
        from datetime import date as _date
        day = _date.fromisoformat(text)
    except ValueError:
        return False
    return day < effective


def verified_task_line_path_records(governance_dir, task_id, *, rows=None,
                                    max_rounds=None, before_round=None,
                                    candidate=None):
    """FIX-717 4.1 / A2 / C4 — verified task-level path records (shared).

    Replays the task line's raw rows in append order: history rows are
    disclose-only, parking rows are control events, goal-line records are
    outside the task-level judgment, field-invalid/unmarked rows are
    rejected (field), and every remaining task-level row is checked against
    the review-path window computed with the same event snapshot, the same
    effective limit, ``before_round = n + 1`` and only the previously
    accepted boundaries.  Returns ``(accepted, rejected)``.  A ledger with
    no conclusion raises ``ValueError`` (never folded into "no records").
    """
    from task_line_events import parking_handoff_at, review_round_parts

    events = task_line_events(governance_dir, task_id)
    if not events.get("ok"):
        raise ValueError(events.get("reason"))
    data = rows if rows is not None else _review_event_rows(governance_dir)
    if data.get("ledger_error"):
        raise ValueError(data["ledger_error"])
    reason = (data.get("no_conclusion") or {}).get(str(task_id))
    if reason:
        raise ValueError(reason)
    task_rounds = []
    for item in data.get("rows") or []:
        if item.get("no_conclusion"):
            continue
        if _review_row_task(item) != str(task_id):
            continue
        round_n = item.get("round")
        if type(round_n) is int:
            task_rounds.append(round_n)
    max_task_round = max(task_rounds) if task_rounds else None
    accepted = []
    rejected = []
    used_rounds = set()
    max_accepted = None
    parked = False
    parked_trigger_round = None
    raw_rows = list(events["rows"])
    if candidate is not None:
        raw_rows.append(candidate)

    def reject(row, category, text, marker=None, task_mismatch=False):
        rejected.append({
            "evd_id": row["evd_id"],
            "category": category,
            "reason": text,
            "trigger_review": (marker or {}).get("trigger_review"),
            "task_part_mismatch": task_mismatch,
        })

    for index, row in enumerate(raw_rows):
        if _task_path_row_historical(row.get("date")):
            continue
        if row.get("type") == TASK_LINE_PARKED_TYPE:
            parked = True
            parked_trigger_round = None
            handoff = parking_handoff_at(raw_rows, index)
            if handoff and handoff.get("ok"):
                main_id = handoff.get("main_row")
                main_accepted = any(
                    item.get("kind") == "boundary"
                    and item.get("evd_id") == main_id
                    for item in accepted)
                if main_accepted:
                    parts = review_round_parts(
                        handoff.get("trigger_review"))
                    parked_trigger_round = parts[1] if parts else None
            continue
        marker = row.get("marker")
        if marker and str(marker.get("line") or "").startswith("goal="):
            continue
        if not marker:
            reject(row, "field", "没有机器标记（missing machine marker）")
            continue
        if str(marker.get("line") or "") != "record_only":
            reject(row, "field", "机器标记的 line 不是 record_only")
            continue
        fields, problem = validate_path_record_fields(
            trigger_id=marker.get("trigger_id"),
            trigger_review=marker.get("trigger_review"),
            switch_type=marker.get("switch_type"),
            line=marker.get("line"),
            unresolved_findings=marker.get("unresolved_findings"))
        if problem:
            reject(row, "field", problem, marker=marker)
            continue
        trigger_review = fields["trigger_review"]
        parts = review_round_parts(trigger_review)
        if parts is None:
            reject(row, "field", "trigger_review unparseable", marker=marker)
            continue
        task_part, n = parts
        if before_round is not None and n >= int(before_round):
            continue
        if task_part != str(task_id):
            reject(row, "trigger",
                   "触发轮任务部分不同（{0} 属于 {1}，本任务 {2}）".format(
                       trigger_review, task_part, task_id),
                   marker=marker, task_mismatch=True)
            continue
        if parked and parked_trigger_round is not None \
                and n == parked_trigger_round:
            accepted.append({
                "evd_id": row["evd_id"], "kind": "unpark",
                "trigger_review": trigger_review,
                "trigger_id": fields["trigger_id"],
                "switch_type": fields["switch_type"],
                "line": fields["line"],
                "unresolved_findings": fields["unresolved_findings"],
            })
            parked = False
            continue
        if before_round is None and (max_task_round is None
                                     or n > max_task_round):
            reject(row, "trigger", "轮号是将来的", marker=marker)
            continue
        if n in used_rounds:
            reject(row, "trigger", "重复引用已经用过的触发轮", marker=marker)
            continue
        if max_accepted is not None and n < max_accepted:
            reject(row, "trigger", "触发轮早于已接受的边界（倒序）",
                   marker=marker)
            continue
        boundaries = [item for item in accepted
                      if item.get("kind") == "boundary"]
        window = review_path_window(
            task_id, "", governance_dir=governance_dir,
            line_paths=[{"trigger_review": item["trigger_review"]}
                        for item in boundaries],
            before_round=n + 1, max_rounds=max_rounds, rows=data)
        if not window.get("ok"):
            raise ValueError(window.get("detail")
                             or "review path window has no conclusion")
        latest = window.get("latest_limit")
        if latest is None:
            reject(row, "trigger", "那一段里没有到限轮", marker=marker)
            continue
        if not (str(latest.get("review_id") or "") == trigger_review
                or latest.get("round") == n):
            reject(row, "trigger", "不是到限轮", marker=marker)
            continue
        accepted.append({
            "evd_id": row["evd_id"], "kind": "boundary",
            "trigger_review": trigger_review,
            "trigger_id": fields["trigger_id"],
            "switch_type": fields["switch_type"],
            "line": fields["line"],
            "unresolved_findings": fields["unresolved_findings"],
        })
        used_rounds.add(n)
        max_accepted = n if max_accepted is None else max(max_accepted, n)
    return accepted, rejected


def verify_task_line_path_candidate(governance_dir, task_id,
                                    trigger_review, *, rows=None,
                                    max_rounds=None):
    """Check whether this receipt's task-level path row would be accepted.

    Uses the SAME shared verifier as check 30: the candidate row is appended
    after the current evidence rows and replayed with the current ledger.
    Returns ``{"accepted": bool, "reason": str, "no_conclusion": bool}``.
    """
    from task_line_events import (TASK_LINE_PATH_TYPE, review_round_parts,
                                  validate_path_record_fields)

    trigger_review = str(trigger_review or "")
    parts = review_round_parts(trigger_review)
    if parts is None:
        return {"accepted": False, "no_conclusion": False,
                "reason": "trigger_review unparseable: {0}".format(
                    trigger_review)}
    task_part, _round_n = parts
    if task_part != str(task_id):
        return {"accepted": False, "no_conclusion": False,
                "reason": ("触发轮任务部分不同（{0} 属于 {1}，本任务 {2}）"
                           .format(trigger_review, task_part, task_id))}
    fields, problem = validate_path_record_fields(
        trigger_id=trigger_review, trigger_review=trigger_review,
        switch_type=SWITCH_MENU[0]["id"], line="record_only",
        unresolved_findings="The reviewed step is still failing")
    if problem:
        return {"accepted": False, "no_conclusion": False,
                "reason": problem}
    candidate_id = "__task_line_candidate__"
    candidate = {
        "evd_id": candidate_id,
        "type": TASK_LINE_PATH_TYPE,
        "date": "",
        "text": "",
        "cells": [],
        "marker": {
            "trigger_id": fields["trigger_id"],
            "trigger_review": fields["trigger_review"],
            "switch_type": fields["switch_type"],
            "line": fields["line"],
            "unresolved_findings": fields["unresolved_findings"],
        },
    }
    try:
        accepted, rejected = verified_task_line_path_records(
            governance_dir, task_id, rows=rows, max_rounds=max_rounds,
            before_round=None, candidate=candidate)
    except (OSError, ValueError) as exc:
        return {"accepted": False, "no_conclusion": True,
                "reason": str(exc)}
    for item in accepted:
        if item.get("evd_id") == candidate_id \
                and item.get("kind") == "boundary":
            return {"accepted": True, "reason": "",
                    "no_conclusion": False}
    for item in rejected:
        if item.get("evd_id") == candidate_id:
            return {"accepted": False, "no_conclusion": False,
                    "reason": str(item.get("reason") or "not accepted")}
    return {"accepted": False, "no_conclusion": False,
            "reason": "candidate was not accepted as a boundary"}


def task_line_new_information(state, evidence, *, governance_dir, task_id):
    """FIX-690 §3.3 — a parked task line re-enters on NEW information.

    The same DEC verifier / EVD row-existence check the line-level
    registration uses (``_referenced_new_information``); "already tried"
    is every DEC/EVD id carried by the task line's existing path and
    parking rows (K-02: an EVD counts only when its own id cell matches).
    """
    tried = [{"stagnation_evidence": row.get("text") or ""}
             for row in state.get("rows") or []]
    return _referenced_new_information(
        evidence, {}, {"tried_paths": tried}, goal="",
        task_ref=str(task_id), governance_dir=governance_dir)


def note_review_accepted(task_id, *, gate, trigger_review="",
                         governance_dir, state_dir=None,
                         timeout_seconds=10.0) -> dict:
    """FIX-690 pass hook — best-effort reconcile of the line markers.

    No marker is cleared here directly: the reconciler archives the line's
    paths and clears its index/pending when the ledger shows a pass.
    """
    if bridge_disabled():
        return {"result": "disabled"}
    task_id = str(task_id or "").strip()
    gate = str(gate or "").strip()
    if not task_id or not gate:
        return {"result": "no_goal", "reason": "no review line (task+gate)"}
    line_key = line_key_for(task_id, gate)
    try:
        scan = _scan_task_artifacts(
            governance_dir, task_id, state_dir=state_dir)
        matches = _running_task_artifacts(scan)
        unreadable = scan["unreadable"]
        if not matches:
            if unreadable:
                return {"result": "disclosed",
                        "error": "goal artifact unreadable: {0}".format(
                            unreadable[0]["error"]),
                        "unreadable_artifacts": unreadable}
            return {"result": "no_goal"}
        path, _data = _pick_task_artifact(matches)
        from governance_store import StoreError, _TargetLock
        try:
            with _TargetLock(path, timeout_seconds):
                goal = path.stem
                working, original, err = _begin_goal_mutation(
                    path, goal, None)
                if err is not None:
                    return {"result": "disclosed",
                            "error": str(err.get("detail") or err)}
                artifact = working
                outcome = _line_switch_accepted(
                    artifact, line_key, governance_dir=governance_dir)

                def build_accepted_result():
                    result = {**outcome, "goal_id": goal,
                              "state": goal_field_str(
                                  artifact, "state", "state",
                                  artifact_path=str(path), default="")}
                    if len(matches) > 1:
                        result["multiple_goals"] = [
                            str(item[0]) for item in matches]
                        result["disclosed"] = True
                    return result

                if outcome.get("ok"):
                    return _commit_goal_artifact(
                        path, artifact, build_accepted_result,
                        original=original)
                return build_accepted_result()
        except StoreError as exc:
            return {"result": "disclosed",
                    "error": "goal artifact lock busy: {0}".format(
                        exc.payload.get("detail", str(exc)))}
    except Exception as exc:  # noqa: BLE001 — best-effort hook, never raises
        return {"result": "disclosed",
                "error": "{0}: {1}".format(type(exc).__name__, exc)}


def note_review_segment_limit(task_id, *, gate, round_n=None,
                              trigger_review="", unresolved_findings_ref="",
                              governance_dir, state_dir=None,
                              timeout_seconds=10.0) -> dict:
    """FIX-690 §1.2/§2.2 — the review-limit hook (third trigger source).

    Scans the goal artifacts bound to ``task_ref``, takes the artifact lock
    and writes/refreshes only the line-level marker.  Every failure is
    converted to a disclosure dict; the review registration never fails
    because the bridge is unavailable.
    """
    if bridge_disabled():
        return {"result": "disabled"}
    task_id = str(task_id or "").strip()
    gate = str(gate or "").strip()
    if not task_id or not gate:
        return {"result": "no_goal", "reason": "no review line (task+gate)"}
    line_key = line_key_for(task_id, gate)
    try:
        scan = _scan_task_artifacts(
            governance_dir, task_id, state_dir=state_dir)
        matches = _running_task_artifacts(scan)
        unreadable = scan["unreadable"]
        if not matches:
            if unreadable:
                return {"result": "disclosed",
                        "error": "goal artifact unreadable: {0}".format(
                            unreadable[0]["error"]),
                        "unreadable_artifacts": unreadable}
            return {"result": "no_goal"}
        path, _data = _pick_task_artifact(matches)
        from governance_store import StoreError, _TargetLock
        try:
            with _TargetLock(path, timeout_seconds):
                goal = path.stem
                working, original, err = _begin_goal_mutation(
                    path, goal, None)
                if err is not None:
                    return {"result": "disclosed",
                            "error": str(err.get("detail") or err)}
                artifact = working
                outcome = _review_limit_trigger(
                    artifact, line_key, trigger_review=trigger_review,
                    trigger_source=LINE_TRIGGER_SOURCE,
                    governance_dir=governance_dir,
                    unresolved_findings_ref=unresolved_findings_ref)

                def build_limit_result():
                    result = {**outcome, "goal_id": goal,
                              "state": goal_field_str(
                                  artifact, "state", "state",
                                  artifact_path=str(path), default="")}
                    if len(matches) > 1:
                        result["multiple_goals"] = [
                            str(item[0]) for item in matches]
                        result["disclosed"] = True
                    if unreadable:
                        result["unreadable_artifacts"] = unreadable
                        result["disclosed"] = True
                    return result

                if outcome.get("result") in (
                        "pending", "already_pending", "parked"):
                    return _commit_goal_artifact(
                        path, artifact, build_limit_result,
                        original=original)
                return build_limit_result()
        except StoreError as exc:
            return {"result": "disclosed",
                    "error": "goal artifact lock busy: {0}".format(
                        exc.payload.get("detail", str(exc)))}
    except Exception as exc:  # noqa: BLE001 — best-effort hook, never raises
        return {"result": "disclosed",
                "error": "{0}: {1}".format(type(exc).__name__, exc)}


def _review_limit_trigger(artifact, line_key, *, trigger_review,
                          trigger_source=LINE_TRIGGER_SOURCE,
                          governance_dir, unresolved_findings_ref="") -> dict:
    """Write/refresh the line's pending marker (never the target's path)."""
    path_state = _as_path_state(artifact)
    pending_map = _goal_path_line_pending(path_state)
    pending_before = line_key in pending_map
    parked = goal_field_dict(
        path_state, "line_parked", "path_state.line_parked", default={})
    if line_key in parked:
        parked_entry = goal_field_dict(
            parked, line_key,
            "path_state.line_parked[{0!r}]".format(line_key))
        return {"result": "already_parked",
                "trigger_id": goal_field_optional_str(
                    parked_entry, "trigger_id",
                    "path_state.line_parked[{0!r}].trigger_id".format(
                        line_key))}
    # N-31: recompute first; an existing old marker is refreshed from the
    # ledger before the no-op judgment.  A no-conclusion ledger does not
    # block the hook: it continues on review_record's own facts and
    # discloses (N-33).
    reconciled = reconcile_line_markers(artifact, line_key,
                                        governance_dir=governance_dir,
                                        write=True)
    reconcile_face = {"result": reconciled.get("result"),
                      "detail": reconciled.get("detail")}
    if not reconciled.get("ok"):
        reconcile_face = {"result": "no_conclusion",
                          "detail": reconciled.get("detail", "")}
    pending = pending_map
    path_state["line_pending"] = pending
    if line_key in pending:
        entry = goal_field_dict(
            pending, line_key,
            "path_state.line_pending[{0!r}]".format(line_key))
        return {"result": "already_pending" if pending_before else "pending",
                "trigger_id": goal_field_optional_str(
                    entry, "trigger_id",
                    "path_state.line_pending[{0!r}].trigger_id".format(
                        line_key)),
                "trigger_review": goal_field_optional_str(
                    entry, "trigger_review",
                    "path_state.line_pending[{0!r}].trigger_review".format(
                        line_key)),
                "reconcile": reconcile_face}
    if line_key in parked:
        parked_entry = goal_field_dict(
            parked, line_key,
            "path_state.line_parked[{0!r}]".format(line_key))
        return {"result": "already_parked",
                "trigger_id": goal_field_optional_str(
                    parked_entry, "trigger_id",
                    "path_state.line_parked[{0!r}].trigger_id".format(
                        line_key))}
    switch_index_map = goal_field_dict(
        path_state, "line_switch_index", "path_state.line_switch_index",
        default={})
    index = goal_field_int(
        switch_index_map, line_key,
        "path_state.line_switch_index[{0!r}]".format(line_key), default=0)
    used = _line_switch_used_types(path_state, line_key)
    if index >= LINE_PARK_AFTER_SWITCHES or len(used) >= len(SWITCH_MENU):
        outcome = _park_line(artifact, line_key,
                             trigger_review=trigger_review,
                             trigger_source=trigger_source)
        outcome["reconcile"] = reconcile_face
        return outcome
    trigger_id = os.urandom(6).hex()
    line_paths_map = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths", default={})
    line_paths = goal_field_list(
        line_paths_map, line_key,
        "path_state.line_paths[{0!r}]".format(line_key), default=[])
    window = review_path_window(
        *_line_key_parts(line_key), governance_dir=governance_dir,
        line_paths=line_paths)
    pending[line_key] = {
        "trigger_id": trigger_id,
        "trigger_review": trigger_review,
        "trigger_source": trigger_source,
        "unresolved_findings": _truncate_text(
            unresolved_findings_ref
            or _last_line_unresolved(path_state, line_key)),
        "path_window": {
            "trigger_review": window.get("window_start") if window.get("ok") else None,
            "nc": window.get("nc") if window.get("ok") else None,
        },
        "disclosed_at": _now_iso(),
    }
    _append_history(artifact, "line_review_limit",
                    note="review_segment_limit",
                    line_key=line_key, trigger_id=trigger_id,
                    trigger_review=trigger_review)
    return {"result": "pending", "trigger_id": trigger_id,
            "trigger_review": trigger_review, "reconcile": reconcile_face}


def _park_line(artifact, line_key, *, trigger_review,
               trigger_source=LINE_TRIGGER_SOURCE) -> dict:
    """FIX-690 §3.1 — park only this review line; the goal stays RUNNING."""
    path_state = _as_path_state(artifact)
    line_paths_map = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths", default={})
    line_paths = list(goal_field_list(
        line_paths_map, line_key,
        "path_state.line_paths[{0!r}]".format(line_key), default=[]))
    used = _line_switch_used_types(path_state, line_key)
    unused = [item["id"] for item in SWITCH_MENU if item["id"] not in used]
    trigger_id = os.urandom(6).hex()
    from governance_readers import render_goal_path_switch_command
    artifact_goal_id = goal_field_optional_str(
        artifact, "goal_id", "goal_id") or "<goal-id>"
    artifact_task_ref = goal_field_optional_str(
        artifact, "task_ref", "task_ref")
    resume_command = render_goal_path_switch_command(
        goal_id=str(artifact_goal_id),
        line_key=line_key, review_id=trigger_review, trigger_id=trigger_id)
    handoff = {
        "handoff_id": os.urandom(8).hex(),
        "line_key": line_key,
        "goal_id": artifact_goal_id,
        "task_ref": artifact_task_ref,
        "gate": _line_key_parts(line_key)[1],
        "trigger_id": trigger_id,
        "trigger_review": trigger_review,
        "trigger_source": trigger_source,
        "reason": "line_switch_exhausted",
        "tried_paths": [_line_path_brief(item) for item in line_paths],
        "unresolved_findings": _truncate_text(
            _last_line_unresolved(path_state, line_key)),
        "suggested_switch_types": unused,
        "resume_condition": "带新的用户裁决号 DEC-<n> 或新证据号 EVD-<n>"
                            "（写进 --stagnation-evidence）用 {0} 再登记"
                            .format(resume_command),
        "parked_at": _now_iso(),
        "accepted_at_park": _marker_from_watermark(artifact),
    }
    path_state.setdefault("line_parked", {})[line_key] = {
        "handoff": handoff,
        "parked_at": handoff["parked_at"],
        "trigger_id": trigger_id,
    }
    pending_map = _goal_path_line_pending(path_state)
    pending_map.pop(line_key, None)
    path_state["line_pending"] = pending_map
    _append_history(artifact, "line_review_parked",
                    note="line switch exhausted", line_key=line_key,
                    trigger_id=trigger_id)
    return {"result": "parked", "trigger_id": trigger_id, "handoff": handoff}


def _line_review_summary(artifact, *, artifact_path=None, view=None) -> dict:
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    _, path_state = view
    pending_map = _goal_path_line_pending(
        path_state, artifact_path=artifact_path)
    pending = {}
    for key in sorted(pending_map):
        field_base = "path_state.line_pending[{0!r}]".format(key)
        used = _line_switch_used_types(
            path_state, key, artifact_path=artifact_path)
        try:
            entry = goal_field_dict(
                pending_map, key, field_base, artifact_path=artifact_path)
            pending[key] = {
                "trigger_id": goal_field_optional_str(
                    entry, "trigger_id", field_base + ".trigger_id",
                    artifact_path=artifact_path),
                "trigger_review": goal_field_optional_str(
                    entry, "trigger_review", field_base + ".trigger_review",
                    artifact_path=artifact_path),
                "trigger_source": goal_field_optional_str(
                    entry, "trigger_source", field_base + ".trigger_source",
                    artifact_path=artifact_path),
                "unresolved_findings": _truncate_text(
                    goal_field_optional_str(
                        entry, "unresolved_findings",
                        field_base + ".unresolved_findings",
                        artifact_path=artifact_path) or ""),
                "path_window": goal_field_nullable(
                    entry, "path_window", field_base + ".path_window",
                    kind="dict", artifact_path=artifact_path, default=None),
                "menu": [item for item in SWITCH_MENU if item["id"] not in used],
            }
        except GoalFieldError as exc:
            pending[key] = {
                "trigger_id": None, "trigger_review": None,
                "trigger_source": None, "unresolved_findings": "",
                "path_window": None,
                "menu": [item for item in SWITCH_MENU if item["id"] not in used],
                "unverified": str(exc),
            }
    parked_map = goal_field_dict(
        path_state, "line_parked", "path_state.line_parked",
        artifact_path=artifact_path, default={})
    parked = {}
    for key in sorted(parked_map):
        field_base = "path_state.line_parked[{0!r}]".format(key)
        try:
            entry = goal_field_dict(
                parked_map, key, field_base, artifact_path=artifact_path)
            handoff = goal_field_dict(
                entry, "handoff", field_base + ".handoff",
                artifact_path=artifact_path, default={})
            parked[key] = {
                "trigger_id": goal_field_optional_str(
                    handoff, "trigger_id", field_base + ".handoff.trigger_id",
                    artifact_path=artifact_path),
                "trigger_review": goal_field_optional_str(
                    handoff, "trigger_review",
                    field_base + ".handoff.trigger_review",
                    artifact_path=artifact_path),
                "trigger_source": goal_field_optional_str(
                    handoff, "trigger_source",
                    field_base + ".handoff.trigger_source",
                    artifact_path=artifact_path),
                "unresolved_findings": _truncate_text(
                    goal_field_optional_str(
                        handoff, "unresolved_findings",
                        field_base + ".handoff.unresolved_findings",
                        artifact_path=artifact_path) or ""),
                "parked_at": goal_field_optional_str(
                    entry, "parked_at", field_base + ".parked_at",
                    artifact_path=artifact_path),
                "handoff": handoff,
                "menu": [],
            }
        except GoalFieldError as exc:
            parked[key] = {
                "trigger_id": None, "trigger_review": None,
                "trigger_source": None, "unresolved_findings": "",
                "parked_at": None, "handoff": {}, "menu": [],
                "unverified": str(exc),
            }
    line_switch_index_raw = goal_field_dict(
        path_state, "line_switch_index", "path_state.line_switch_index",
        artifact_path=artifact_path, default={})
    line_switch_index = {}
    for key in line_switch_index_raw:
        field = "path_state.line_switch_index[{0!r}]".format(key)
        value = goal_field_int(
            line_switch_index_raw, key, field,
            artifact_path=artifact_path)
        if value < 0:
            raise GoalFieldError(
                field, "must be a non-negative integer",
                artifact_path=artifact_path)
        line_switch_index[key] = value
    line_paths_map = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths",
        artifact_path=artifact_path, default={})
    line_paths = {}
    for key in line_paths_map:
        field_base = "path_state.line_paths[{0!r}]".format(key)
        records = goal_field_list(
            line_paths_map, key, field_base, artifact_path=artifact_path,
            default=[])
        line_paths[key] = [
            _line_path_brief(
                item, artifact_path=artifact_path,
                field_base="{0}[{1}]".format(field_base, index))
            for index, item in enumerate(records)]
    return {
        "line_pending": pending,
        "line_parked": parked,
        "line_switch_index": dict(line_switch_index),
        "line_paths": line_paths,
    }


def decider_is_user(decider_cell) -> bool:
    """The ONE user-decider judgment (规则补充台账 补充 6; K2 R21 N-1).

    True only when the cell, after stripping outer whitespace, STARTS WITH
    「用户」 — a coordinator cell that merely mentions 用户 in parentheses is
    not a user decision.  The review-fuse side and the goal bridge import
    this single predicate (V7 does too); it depends on no other module.
    """
    return str(decider_cell or "").strip().startswith("用户")


def verify_user_decision(dec_id, *, governance_dir, scope_token="",
                         task_ref="", timeout_seconds=10.0) -> dict:
    """FIX-690 §3.4 — the shared user-decision verifier.

    The id must be ``DEC-<n>``; the decision ledger (hot or archived) must
    carry exactly one row with that id, its decider cell must start with
    「用户」 after stripping outer whitespace (the single judgment of
    :func:`decider_is_user`), and its content must name the goal
    (``scope_token``) or the task (``task_ref``) — design §3.4 item 3 — or
    carry an explicit continue/续跑/恢复 direction.  An unreadable ledger
    rejects (fail-closed).
    """
    dec_id = str(dec_id or "").strip()
    if not _DEC_ID_RE.fullmatch(dec_id):
        return {"ok": False,
                "reason": "authorized_by must be an existing user decision "
                          "DEC-<n> naming this goal (got {0!r})".format(dec_id)}
    try:
        from enforcement import _archive_limit_matches, _hot_limit_matches
        hot = _hot_limit_matches(Path(governance_dir), dec_id,
                                 timeout_seconds)
        archived, _disclosures = _archive_limit_matches(
            Path(governance_dir), dec_id)
    except Exception as exc:  # _LimitReadError or an import/path failure
        return {"ok": False,
                "reason": "decision ledger unreadable: {0}".format(exc)}
    matches = list(hot) + list(archived)
    if len(matches) != 1:
        return {"ok": False,
                "reason": "expected exactly one decision row {0}; found {1}"
                          .format(dec_id, len(matches))}
    record = matches[0]
    decider = str(record.get("decider") or "")
    content = str(record.get("content") or "")
    if not decider_is_user(decider):
        return {"ok": False,
                "reason": "decision {0} decider does not start with 用户"
                          .format(dec_id)}
    scope_tokens = [token for token in (str(scope_token or ""),
                                        str(task_ref or "")) if token]
    named = any(token in content for token in scope_tokens)
    if not named and not any(word in content for word in ("继续", "续跑", "恢复")):
        return {"ok": False,
                "reason": "decision {0} does not name this goal/task and "
                          "carries no continue/续跑/恢复 direction".format(
                              dec_id)}
    return {"ok": True, "id": dec_id, "origin": record.get("origin"),
            "decider": decider}


def _referenced_new_information(evidence, path_state, handoff, *,
                                line_key=None, goal="", task_ref="",
                                governance_dir) -> dict:
    """FIX-690 §3.3 — the re-entry evidence must carry NEW DEC/EVD ids."""
    text = str(evidence or "")
    candidates = sorted(set(_TECH_DEC_ID_RE.findall(text))
                        | set(_EVD_ID_RE.findall(text)))
    tried = [json.dumps(handoff or {}, ensure_ascii=False, sort_keys=True)]
    for item in (handoff or {}).get("tried_paths") or []:
        tried.append(str(item.get("stagnation_evidence") or ""))
    for item in goal_field_list(
            path_state, "paths", "path_state.paths", default=[]):
        if isinstance(item, dict):
            tried.append(goal_field_optional_str(
                item, "stagnation_evidence",
                "path_state.paths[].stagnation_evidence") or "")
    line_paths_map = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths", default={})
    line_keys = [line_key] if line_key else list(line_paths_map.keys())
    for key in line_keys:
        for item in goal_field_list(
                line_paths_map, str(key),
                "path_state.line_paths[{0!r}]".format(key), default=[]):
            if isinstance(item, dict):
                tried.append(goal_field_optional_str(
                    item, "stagnation_evidence",
                    "path_state.line_paths[].stagnation_evidence") or "")
    tried_text = "\n".join(tried)
    new_ids = [item for item in candidates
               if not re.search(r"\b{0}\b".format(re.escape(item)),
                                tried_text)]
    if not new_ids:
        return {"ok": False,
                "reason": "parked_recovery_requires_new_information: the "
                          "evidence carries no new DEC-<n>/EVD-<n> "
                          "(already tried: {0})".format(
                              ", ".join(candidates) or "none")}
    failures = []
    for item in new_ids:
        if item.startswith("DEC-"):
            verdict = verify_user_decision(
                item, governance_dir=governance_dir, scope_token=goal,
                task_ref=task_ref)
            if not verdict["ok"]:
                failures.append("{0}: {1}".format(item, verdict["reason"]))
        else:
            try:
                from governance_archive_data import GovernanceDataSource
                # N-4: strict evidence-row id match (the row's id cell),
                # not a mention anywhere in the ledger.
                found = GovernanceDataSource(
                    Path(governance_dir)).find_row(item)
            except (OSError, ValueError) as exc:
                failures.append("{0}: evidence ledger unreadable ({1})"
                                .format(item, exc))
                continue
            if found is None:
                failures.append("{0}: no such evidence row in the hot or "
                                "archived ledger".format(item))
    if failures:
        return {"ok": False,
                "reason": "parked_recovery_requires_new_information: "
                          + "; ".join(failures)}
    return {"ok": True, "ids": new_ids}


def _goal_watermark(artifact, *, artifact_path=None, default=None):
    return goal_field_nullable(
        artifact, "progress_watermark", "progress_watermark", kind="dict",
        artifact_path=artifact_path, default=default)


def _goal_no_result_streak(artifact, *, artifact_path=None) -> int:
    watermark = _goal_watermark(
        artifact, artifact_path=artifact_path, default={}) or {}
    return goal_field_int(
        watermark, "no_result_streak", "progress_watermark.no_result_streak",
        artifact_path=artifact_path, default=0)


def _goal_tree_stop_pending(artifact, *, artifact_path=None) -> bool:
    tree_stop = goal_field_nullable(
        artifact, "tree_stop", "tree_stop", kind="dict",
        artifact_path=artifact_path, default=None) or {}
    return goal_field_optional_str(
        tree_stop, "status", "tree_stop.status",
        artifact_path=artifact_path) == "PENDING"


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
    watermark = _goal_watermark(artifact, default=None)
    if watermark is None:
        watermark = {}
        artifact["progress_watermark"] = watermark
    streak = goal_field_int(
        watermark, "no_result_streak", "progress_watermark.no_result_streak",
        default=0)
    if progress["accepted_new"]:
        streak = 0
    elif progress["gate_event"] or progress["active_review"]:
        streak = streak
    else:
        streak += max(0, int(round_delta))
    previous_rounds = goal_field_nullable(
        watermark, "rounds_used", "progress_watermark.rounds_used",
        kind="int", default=None)
    record_seq = goal_field_int(
        watermark, "record_seq", "progress_watermark.record_seq", default=0)
    watermark.update({
        "record_seq": record_seq + 1,
        "rounds_used": current_rounds if current_rounds is not None else previous_rounds,
        "units": progress["snapshot"],
        "delivery_pass": progress["delivery_pass"],
        "no_result_streak": streak,
        "usage": _usage_values(artifact),
    })


def _round_delta(artifact, progress, current_rounds, measurements) -> int:
    watermark = _goal_watermark(artifact, default={}) or {}
    previous = goal_field_nullable(
        watermark, "rounds_used", "progress_watermark.rounds_used",
        kind="int", default=None)
    if current_rounds is not None and previous is not None:
        return max(0, int(current_rounds) - previous)
    config = _effective_budget_config(artifact)
    rounds_spec = goal_field_dict(
        config, "rounds", "budget_config['rounds']", default={})
    source = goal_field_str(
        rounds_spec, "source", "budget_config['rounds'].source",
        default="default")
    if source == "user":
        return 1
    previous_usage = goal_field_nullable(
        watermark, "usage", "progress_watermark.usage", kind="dict",
        default=None) or {}
    current_usage = _usage_values(artifact)
    advanced = any(
        float(current_usage.get(dimension, 0))
        > goal_field_number(
            previous_usage, dimension,
            "progress_watermark.usage[{0!r}]".format(dimension),
            default=0.0)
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
    watermark = _goal_watermark(artifact, default={}) or {}
    delivery_pass = bool((progress or {}).get("delivery_pass"))
    from delivery_acceptance import RECEIPT
    return {
        "reason": reason,
        "no_result_streak": goal_field_int(
            watermark, "no_result_streak",
            "progress_watermark.no_result_streak", default=0),
        "budget": used_lines,
        "trigger": source,
        "gate_events": _gate_event_refs(progress),
        "delivery_receipt": {
            "path": RECEIPT,
            "pass": delivery_pass,
            "contract_sha256": goal_field_optional_str(
                artifact, "contract_sha256", "contract_sha256"),
        },
        "progress_watermark": {
            "record_seq": goal_field_int(
                watermark, "record_seq",
                "progress_watermark.record_seq", default=0),
            "rounds_used": goal_field_nullable(
                watermark, "rounds_used", "progress_watermark.rounds_used",
                kind="int", default=None),
            "delivery_pass": goal_field_bool(
                watermark, "delivery_pass",
                "progress_watermark.delivery_pass", default=False),
            "no_result_streak": goal_field_int(
                watermark, "no_result_streak",
                "progress_watermark.no_result_streak", default=0),
        },
    }


def _path_trigger(artifact, reason, advisory_dimensions, *, source="record",
                  progress=None) -> dict:
    """End the current path and either wait for a switch or park the goal."""
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    path["ended_at"] = _now_iso()
    path["ended_reason"] = reason
    path_has_accepted = goal_field_bool(
        path_state, "path_has_accepted", "path_state.path_has_accepted",
        default=False)
    if path_has_accepted:
        # The path did produce an accepted result; it is not an empty path.
        path_state["consecutive_empty_paths"] = 0
        path_state["empty_segment_path_ids"] = []
    else:
        empty_count = goal_field_int(
            path_state, "consecutive_empty_paths",
            "path_state.consecutive_empty_paths", default=0)
        path_state["consecutive_empty_paths"] = empty_count + 1
        empty_ids = goal_field_list(
            path_state, "empty_segment_path_ids",
            "path_state.empty_segment_path_ids", default=[])
        path_id = goal_field_optional_str(path, "path_id", "path_state.paths[].path_id")
        if path_id not in empty_ids:
            path_state["empty_segment_path_ids"] = list(empty_ids) + [path_id]
    empty_segment_ids = goal_field_list(
        path_state, "empty_segment_path_ids",
        "path_state.empty_segment_path_ids", default=[])
    paths_list = goal_field_list(
        path_state, "paths", "path_state.paths", default=[])
    segment = [item for item in paths_list
               if goal_field_optional_str(
                   item, "path_id", "path_state.paths[].path_id")
               in empty_segment_ids]
    used_types = {goal_field_nullable(
        item, "switch_type", "path_state.paths[].switch_type",
        kind="str", default=None) for item in segment}
    used_types.discard(None)
    unused = [item["id"] for item in SWITCH_MENU if item["id"] not in used_types]
    trigger_id = os.urandom(6).hex()
    config = _effective_budget_config(artifact)
    used = _usage_values(artifact)
    fields_base = "path_state.paths[{0!r}]".format(
        goal_field_optional_str(path, "path_id", "path_state.paths[].path_id"))
    budget_lines_map = goal_field_dict(
        path, "budget_lines", fields_base + ".budget_lines", default={})
    lines = {dimension: goal_field_number(
        budget_lines_map, dimension,
        "{0}.budget_lines[{1!r}]".format(fields_base, dimension),
        default=0.0)
        for dimension in _BUDGET_LINE_DIMENSIONS}
    used_lines = {dimension: {"used": used.get(dimension),
                              "line": lines.get(dimension)}
                  for dimension in _BUDGET_LINE_DIMENSIONS
                  if dimension in config}
    marker = _marker_from_watermark(artifact)
    empty_count_now = goal_field_int(
        path_state, "consecutive_empty_paths",
        "path_state.consecutive_empty_paths", default=0)
    dead_end = (empty_count_now >= PATH_PARK_AFTER_EMPTY_PATHS
                or not unused)
    if dead_end:
        path_state["switch_pending"] = False
        path_state["pending_switch"] = None
        path_state["parked"] = True
        handoff = {
            "handoff_id": os.urandom(8).hex(),
            "goal_id": goal_field_optional_str(artifact, "goal_id", "goal_id"),
            "trigger_id": trigger_id,
            "original_intent": goal_field_optional_str(
                artifact, "original_intent", "original_intent") or "",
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


def _goal_path_artifact_view(artifact, *, artifact_path=None):
    """Read-only normalized artifact view (single shared normalizer)."""
    view = dict(artifact)
    normalized = _as_path_state(
        artifact, copy_state=True, artifact_path=artifact_path)
    view["path_state"] = normalized
    return view, normalized


def _valid_path_trigger_id(value):
    # Machine identities are validated on the RAW string; stripping would
    # silently turn a different (invalid) value into an executable identity.
    if isinstance(value, str) and value.strip() \
            and _PATH_TRIGGER_ID_RE.fullmatch(value):
        return value
    return None


def _valid_path_trigger_review(value):
    if isinstance(value, str) and value.strip() \
            and _REVIEW_ROUND_RE.fullmatch(value):
        return value
    return None


def _line_reconcile_facts(view, line_keys, governance_dir,
                          reconcile_details, *, artifact_path=None):
    if isinstance(reconcile_details, dict):
        return reconcile_details
    if not line_keys or not governance_dir:
        return {}
    try:
        data = _review_event_rows(governance_dir)
    except Exception as exc:  # noqa: BLE001 — unreadable ledger = no conclusion
        return {key: {"result": "no_conclusion", "detail": str(exc)}
                for key in line_keys}
    ps = _as_path_state(view)
    pending_map = _goal_path_line_pending(
        ps, artifact_path=artifact_path)
    facts = {}
    for key in line_keys:
        try:
            reconciled = reconcile_line_markers(
                view, key, governance_dir=governance_dir, write=False,
                rows=data)
        except Exception as exc:  # noqa: BLE001 — disclose, never raise
            facts[key] = {"result": "no_conclusion", "detail": str(exc)}
            continue
        pending = (goal_field_dict(
            pending_map, key,
            "path_state.line_pending[{0!r}]".format(key),
            artifact_path=artifact_path) if key in pending_map else {})
        if reconciled.get("ok"):
            detail = {
                "result": reconciled.get("result"),
                "trigger_review": reconciled.get("trigger_review"),
                "trigger_id": None,
                "marker_trigger_review": goal_field_optional_str(
                    pending, "trigger_review",
                    "path_state.line_pending[{0!r}].trigger_review".format(key),
                    artifact_path=artifact_path),
                "marker_trigger_id": goal_field_optional_str(
                    pending, "trigger_id",
                    "path_state.line_pending[{0!r}].trigger_id".format(key),
                    artifact_path=artifact_path),
                "accepted_round": reconciled.get("accepted_round"),
                "window": reconciled.get("window"),
            }
            if (detail["result"] == "pending"
                    and detail["marker_trigger_review"]
                    == detail["trigger_review"]):
                detail["trigger_id"] = detail["marker_trigger_id"]
        else:
            detail = {"result": "no_conclusion",
                      "detail": reconciled.get("detail", "")}
        facts[key] = detail
    return facts


def goal_path_switch_judgment(artifact, *, line_key=None, governance_dir=None,
                              reconcile_details=None, artifact_path=None,
                              view=None):
    """FIX-717 M1-01/N1-02 — the ONE read-only applicability judgment.

    Returns the whole-goal registration facts and every relevant review
    line's registration facts (whether registration is allowed, which
    trigger facts are real, whether new information is required and what to
    verify when it is not).  Status text, record refusals and the parked-line
    guard format this judgment; they do not guess state independently.
    """
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    view, ps = view
    state = goal_field_str(
        artifact, "state", "state", artifact_path=artifact_path, default="")
    goal_id = goal_field_str(
        artifact, "goal_id", "goal_id", artifact_path=artifact_path, default="")
    task_ref = goal_field_str(
        artifact, "task_ref", "task_ref", artifact_path=artifact_path,
        default="")
    tree_stop = goal_field_nullable(
        artifact, "tree_stop", "tree_stop", kind="dict",
        artifact_path=artifact_path, default=None)
    tree_status = (goal_field_str(
        tree_stop, "status", "tree_stop.status",
        artifact_path=artifact_path, default="")
        if isinstance(tree_stop, dict) else "")
    tree_pending = tree_status == "PENDING"

    switch_pending = goal_field_bool(
        ps, "switch_pending", "path_state.switch_pending",
        artifact_path=artifact_path, default=False)
    pending = goal_field_nullable(
        ps, "pending_switch", "path_state.pending_switch", kind="dict",
        artifact_path=artifact_path, default=None) or {}
    handoff = goal_field_nullable(
        ps, "handoff", "path_state.handoff", kind="dict",
        artifact_path=artifact_path, default=None) or {}
    pending_trigger_id = goal_field_optional_str(
        pending, "trigger_id", "path_state.pending_switch.trigger_id",
        artifact_path=artifact_path)
    handoff_trigger_id = goal_field_optional_str(
        handoff, "trigger_id", "path_state.handoff.trigger_id",
        artifact_path=artifact_path)
    mode = "none"
    trigger_source = None
    trigger_id = None
    requires_new_info = False
    verify_reason = ""
    if state == "RUNNING":
        if switch_pending:
            mode = "switch_pending"
            trigger_source = "pending_switch"
            trigger_id = _valid_path_trigger_id(pending_trigger_id)
            if trigger_id is None:
                verify_reason = "pending_switch lacks a real trigger_id"
        elif goal_field_bool(
                ps, "parked", "path_state.parked",
                artifact_path=artifact_path, default=False):
            verify_reason = ("goal is RUNNING with a stale parked flag but no "
                             "switch_pending trigger; verify the artifact")
    elif state == "PARKED":
        mode = "parked"
        requires_new_info = True
        if switch_pending:
            trigger_source = "pending_switch"
            trigger_id = _valid_path_trigger_id(pending_trigger_id)
            if trigger_id is None:
                verify_reason = "pending_switch lacks a real trigger_id"
        else:
            trigger_source = "handoff"
            trigger_id = _valid_path_trigger_id(handoff_trigger_id)
            if trigger_id is None:
                verify_reason = "handoff lacks a real trigger_id"
    elif state in ("DRAINING", "CHECKPOINTED"):
        mode = "legacy_recovery"
        requires_new_info = True
        if switch_pending:
            trigger_source = "pending_switch"
            trigger_id = _valid_path_trigger_id(pending_trigger_id)
            if trigger_id is None:
                verify_reason = "pending_switch lacks a real trigger_id"
        else:
            trigger_source = "legacy_recovery"
            trigger_id = _valid_path_trigger_id(_legacy_recovery_token(artifact))
    if tree_pending:
        verify_reason = ("tree_stop PENDING — settle the DSH tree tail first; "
                         "verify with goal-bridge --action status --goal "
                         "{0}".format(goal_id))
    whole_allowed = mode != "none" and trigger_id is not None
    whole_executable = whole_allowed and not tree_pending
    whole = {
        "state": state,
        "tree_stop_pending": tree_pending,
        "mode": mode,
        "allowed": whole_allowed,
        "executable": whole_executable,
        "trigger_id": trigger_id,
        "trigger_source": trigger_source,
        "requires_new_info": requires_new_info,
        "command_kind": "whole_path_switch" if whole_executable else None,
        "verify_reason": verify_reason,
    }

    line_keys = set()
    line_collections = {}
    for name in ("line_pending", "line_parked", "line_paths",
                 "line_path_history", "line_switch_index"):
        if name == "line_pending":
            value = _goal_path_line_pending(ps, artifact_path=artifact_path)
        else:
            value = goal_field_dict(
                ps, name, "path_state." + name, artifact_path=artifact_path,
                default={})
        line_collections[name] = value
        line_keys.update(str(key) for key in value)
    if isinstance(reconcile_details, dict):
        line_keys.update(str(key) for key in reconcile_details)
    if line_key:
        line_keys.add(str(line_key))
    reconcile = _line_reconcile_facts(
        view, sorted(line_keys), governance_dir, reconcile_details,
        artifact_path=artifact_path)
    lines = {}
    for key in sorted(line_keys):
        parked_map = line_collections["line_parked"]
        pending_map = line_collections["line_pending"]
        parked = key in parked_map
        entry = (goal_field_dict(
            parked_map, key,
            "path_state.line_parked[{0!r}]".format(key),
            artifact_path=artifact_path) if parked else None)
        detail = reconcile.get(key) if isinstance(reconcile.get(key), dict) else {}
        result = detail.get("result")
        reconcile_ok = result not in (None, "no_conclusion")
        line_task = _line_key_parts(key)[0]
        task_match = bool(task_ref) and line_task == task_ref
        reasons = []
        if tree_pending:
            reasons.append("tree_stop PENDING — settle the tree tail first")
        if state != "RUNNING":
            reasons.append("goal state {0} does not allow line-level "
                           "path-switch".format(state or "unknown"))
        if not task_match:
            reasons.append("line task does not match goal task_ref")
        if not reconcile_ok:
            reasons.append("reconcile no_conclusion: {0}".format(
                detail.get("detail") or "no reconcile result"))
        if parked:
            entry = entry if isinstance(entry, dict) else {}
            handoff = goal_field_dict(
                entry, "handoff",
                "path_state.line_parked[{0!r}].handoff".format(key),
                artifact_path=artifact_path, default={})
            entry_id = goal_field_optional_str(
                entry, "trigger_id",
                "path_state.line_parked[{0!r}].trigger_id".format(key),
                artifact_path=artifact_path)
            entry_review = goal_field_optional_str(
                entry, "trigger_review",
                "path_state.line_parked[{0!r}].trigger_review".format(key),
                artifact_path=artifact_path)
            handoff_id = goal_field_optional_str(
                handoff, "trigger_id",
                "path_state.line_parked[{0!r}].handoff.trigger_id".format(key),
                artifact_path=artifact_path)
            handoff_review = goal_field_optional_str(
                handoff, "trigger_review",
                "path_state.line_parked[{0!r}].handoff.trigger_review".format(
                    key), artifact_path=artifact_path)
            conflict = bool(
                (entry_id and handoff_id and entry_id != handoff_id)
                or (entry_review and handoff_review
                    and entry_review != handoff_review))
            if conflict:
                reasons.append("parked entry/handoff trigger conflict")
            valid_id = _valid_path_trigger_id(handoff_id)
            valid_review = _valid_path_trigger_review(handoff_review)
            if valid_id is None or valid_review is None:
                reasons.append("handoff trigger facts missing or invalid")
            executable = not reasons
            line_face = {
                "line_key": key,
                "parked": True,
                "mode": "parked",
                "allowed": executable,
                "executable": executable,
                "trigger_id": valid_id if executable else None,
                "trigger_review": valid_review if executable else None,
                "trigger_source": "handoff" if executable else None,
                "requires_new_info": True,
                "command_kind": "goal_line_parked" if executable else None,
                "reconcile_result": result,
                "verify_reason": "; ".join(reasons),
                "entry_trigger_id": entry_id,
                "handoff": handoff,
            }
        else:
            pending_present = key in pending_map
            pending_entry = {}
            marker_review_raw = None
            marker_id_raw = None
            marker_field_error = ""
            if pending_present:
                try:
                    pending_entry = goal_field_dict(
                        pending_map, key,
                        "path_state.line_pending[{0!r}]".format(key),
                        artifact_path=artifact_path)
                    marker_review_raw = goal_field_optional_str(
                        pending_entry, "trigger_review",
                        "path_state.line_pending[{0!r}].trigger_review".format(
                            key), artifact_path=artifact_path)
                    marker_id_raw = goal_field_optional_str(
                        pending_entry, "trigger_id",
                        "path_state.line_pending[{0!r}].trigger_id".format(key),
                        artifact_path=artifact_path)
                except GoalFieldError as exc:
                    marker_field_error = str(exc)
                    pending_entry = {}
                    marker_review_raw = None
                    marker_id_raw = None
            marker_state = "none"
            if pending_present:
                marker_state = ("stale"
                                if _valid_path_trigger_review(
                                    marker_review_raw) is not None
                                else "invalid")
            if marker_field_error:
                reasons.append(marker_field_error)
            if result == "pending":
                trigger_review = _valid_path_trigger_review(
                    detail.get("trigger_review"))
                if trigger_review is None:
                    reasons.append("reconcile pending lacks a valid "
                                   "trigger_review")
                use_id = None
                if pending_present:
                    marker_review_valid = _valid_path_trigger_review(
                        marker_review_raw)
                    if (trigger_review is not None
                            and marker_review_valid == trigger_review):
                        valid_id = _valid_path_trigger_id(marker_id_raw)
                        if valid_id is not None:
                            marker_state = "valid"
                            use_id = valid_id
                        else:
                            marker_state = "invalid"
                            reasons.append("current pending marker has an "
                                           "invalid trigger_id")
                    elif marker_review_valid is not None:
                        marker_state = "stale"
                    else:
                        marker_state = "invalid"
                        reasons.append("pending marker has an invalid "
                                       "trigger_review")
                executable = not reasons
                line_face = {
                    "line_key": key,
                    "parked": False,
                    "mode": "pending",
                    "allowed": executable,
                    "executable": executable,
                    "marker_state": marker_state,
                    "trigger_id": use_id if executable else None,
                    "trigger_review": trigger_review if executable else None,
                    "trigger_source": "pending" if executable else None,
                    "requires_new_info": False,
                    "command_kind": ("goal_line_pending"
                                     if executable else None),
                    "reconcile_result": result,
                    "verify_reason": "; ".join(reasons),
                }
            else:
                if result in ("accepted", "no_limit"):
                    reasons.append("reconcile result {0} has no pending "
                                   "limit".format(result))
                elif result is None:
                    reasons.append("reconcile has no result")
                line_face = {
                    "line_key": key,
                    "parked": False,
                    "mode": "none",
                    "allowed": False,
                    "executable": False,
                    "marker_state": marker_state,
                    "trigger_id": None,
                    "trigger_review": None,
                    "trigger_source": None,
                    "requires_new_info": False,
                    "command_kind": None,
                    "reconcile_result": result,
                    "verify_reason": "; ".join(reasons),
                }
        lines[key] = line_face
    return {
        "goal_id": goal_id,
        "state": state,
        "tree_stop_pending": tree_pending,
        "whole": whole,
        "lines": lines,
    }


def _tree_tail_pending_error(goal):
    return _error(
        CODE_TREE_TAIL_PENDING,
        "DSH 树尾部尚未结算：先由宿主自动 tree-settle 完成尾部，再登记 "
        "path-switch；运行 goal-bridge --action status --goal {0} 核验"
        .format(goal))


def _path_switch_error(artifact, *, governance_dir=None, judgment=None):
    path_state = _as_path_state(artifact)
    goal_id = goal_field_optional_str(artifact, "goal_id", "goal_id") or ""
    if judgment is None:
        judgment = goal_path_switch_judgment(
            artifact, governance_dir=governance_dir)
    whole = judgment.get("whole") or {}
    trigger_id = whole.get("trigger_id")
    from governance_readers import render_goal_whole_path_switch_command
    extra = {}
    if whole.get("command_kind") == "whole_path_switch" and trigger_id:
        command = render_goal_whole_path_switch_command(
            goal_id, trigger_id)
        detail = ("当前路径已结束（旧路径 record 被拒）：按 switch_menu 用 "
                  "{0} 登记新路径；不要停下等用户".format(command))
        extra["command"] = command
    elif whole.get("tree_stop_pending"):
        detail = (
            "当前路径已结束（旧路径 record 被拒），但 DSH 树尾部尚未结算："
            "先由宿主自动 tree-settle 完成尾部；当前不能生成可执行换路径"
            "命令；运行 goal-bridge --action status --goal {0} 核验；不要"
            "停下等用户".format(goal_id))
    else:
        detail = (
            "当前路径已结束（旧路径 record 被拒）：{0}；先运行 "
            "goal-bridge --action status --goal {1} 核验并修复待登记标记"
            "后再登记；不要停下等用户".format(
                whole.get("verify_reason") or "没有可执行的整目标换法触发事实",
                goal_id))
    return _error(
        CODE_PATH_SWITCH_REQUIRED,
        detail,
        switch_menu=list(SWITCH_MENU),
        trigger_id=trigger_id,
        path_budget=_path_budget_summary(artifact),
        artifact_revision=_goal_revision_value(artifact),
        current_path_id=goal_field_optional_str(
            path_state, "current_path_id", "path_state.current_path_id"),
        **extra,
    )


def _goal_parked_error(artifact, *, governance_dir=None, judgment=None):
    path_state = _as_path_state(artifact)
    goal_id = goal_field_optional_str(artifact, "goal_id", "goal_id") or ""
    handoff = goal_field_nullable(
        path_state, "handoff", "path_state.handoff",
        kind="dict", default=None) or {}
    if judgment is None:
        judgment = goal_path_switch_judgment(
            artifact, governance_dir=governance_dir)
    whole = judgment.get("whole") or {}
    trigger_id = whole.get("trigger_id")
    from governance_readers import render_goal_whole_path_switch_command
    extra = {}
    if whole.get("command_kind") == "whole_path_switch" and trigger_id:
        command = render_goal_whole_path_switch_command(
            goal_id, trigger_id)
        detail = (
            "目标停放（PARKED）：交接见 handoff；带新的 DEC-<n> 或 EVD-<n>"
            "（写进 --stagnation-evidence）用 {0} 登记新路径恢复"
            "（无需 --authorized-by），或用户 --action ruling --decision "
            "abort；会话继续其他工作".format(command))
        extra["command"] = command
    elif whole.get("tree_stop_pending"):
        detail = (
            "目标停放（PARKED），但 DSH 树尾部尚未结算：先由宿主自动 "
            "tree-settle 完成尾部；当前不能生成可执行换路径命令；运行 "
            "goal-bridge --action status --goal {0} 核验；会话继续其他工作"
            .format(goal_id))
    else:
        detail = (
            "目标停放（PARKED）：{0}，无法生成可执行换路径命令；先运行 "
            "goal-bridge --action status --goal {1} 核验 handoff 后再登记"
            "（无需 --authorized-by），或用户 --action ruling --decision "
            "abort；会话继续其他工作".format(
                whole.get("verify_reason") or "交接缺少真实触发号",
                goal_id))
    return _error(
        CODE_GOAL_PARKED,
        detail,
        handoff=handoff,
        artifact_revision=_goal_revision_value(artifact),
        current_path_id=goal_field_optional_str(
            path_state, "current_path_id", "path_state.current_path_id"),
        **extra,
    )


def _reopen_current_path_window(artifact) -> None:
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    used = _usage_values(artifact)
    config = _effective_budget_config(artifact)
    path_id = goal_field_optional_str(path, "path_id", "path_state.paths[].path_id")
    field_base = "path_state.paths[{0!r}]".format(path_id)
    for map_key in ("path_start_usage", "budget_allowance",
                    "budget_lines", "budget_triggered"):
        goal_field_dict(path, map_key, field_base + "." + map_key, default={})
    for dimension in _BUDGET_LINE_DIMENSIONS:
        path["path_start_usage"][dimension] = used.get(dimension, 0.0)
        path["budget_allowance"][dimension] = (
            _budget_allowance(
                config[dimension],
                "budget_config[{0!r}]".format(dimension))
            if dimension in config else 0.0)
        path["budget_lines"][dimension] = (
            path["path_start_usage"][dimension] + path["budget_allowance"][dimension])
        path["budget_triggered"][dimension] = False
    path["ended_reason"] = None
    path["ended_at"] = None
    path["reopened_at"] = _now_iso()
    path_state["path_has_accepted"] = False
    path_state["consecutive_empty_paths"] = 0
    path_state["empty_segment_path_ids"] = [path_id]
    watermark = _goal_watermark(artifact, default=None)
    if watermark is not None:
        goal_field_int(
            watermark, "no_result_streak",
            "progress_watermark.no_result_streak", default=0)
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
    recovered_revision = _increment_goal_revision(artifact)
    path_state["last_recovery_revision"] = recovered_revision
    if progress["accepted_new"]:
        _advance_watermark(artifact, progress, None, 0)
    else:
        watermark = _goal_watermark(artifact, default=None)
        if watermark is not None:
            watermark["units"] = progress["snapshot"]
            watermark["delivery_pass"] = progress["delivery_pass"]


def _resume_from_park(artifact, progress) -> None:
    path_state = _as_path_state(artifact)
    _record_accepted(artifact, path_state)
    path_state["parked"] = False
    handoff = goal_field_nullable(
        path_state, "handoff", "path_state.handoff",
        kind="dict", default=None)
    if handoff is not None:
        handoff_history = goal_field_list(
            path_state, "handoff_history", "path_state.handoff_history",
            default=[])
        handoff_history.append(handoff)
        path_state["handoff_history"] = handoff_history
    path_state["handoff"] = None
    path = _current_path(path_state)
    path["ended_reason"] = None
    path["ended_at"] = None
    path["reopened_at"] = _now_iso()
    _transition(artifact, "progress_resume",
                note="accepted result while parked")
    recovered_revision = _increment_goal_revision(artifact)
    path_state["last_recovery_revision"] = recovered_revision
    if progress["accepted_new"]:
        _advance_watermark(artifact, progress, None, 0)
    else:
        watermark = _goal_watermark(artifact, default=None)
        if watermark is not None:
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
    stored = goal_field_str(
        artifact, "rules_version", "rules_version",
        default=_default_rules_version())
    if current == stored:
        return False
    history = goal_field_list(
        artifact, "transition_history", "transition_history", default=[])
    history.append({
        "from": goal_field_str(artifact, "state", "state", default=""),
        "to": goal_field_str(artifact, "state", "state", default=""),
        "trigger": "rules_version_changed", "at": _now_iso(),
        "note": "{0} -> {1} (loud disclosure — mid-session hot upgrade "
                "stays forbidden, DEC-330; rules changes take effect "
                "via checkpoint + a NEW session)".format(stored, current),
        "rules_version_changed": True,
    })
    artifact["transition_history"] = history
    artifact["rules_version"] = current
    return True


def record_execution(goal_id, *, rounds=None, tokens=None, seconds=None,
                     cost=None, in_flight=False, task_ref="", governance_dir,
                     state_dir=None, config=None, usage_source="manual",
                     line_key=None, timeout_seconds=10.0) -> dict:
    """Record one execution attempt + fresh usage measurements.

    Budget lines are per path; accepted results only remind, no-result
    lines and stagnation end the path and require a ``path-switch``; a
    third empty path (or an exhausted segment menu) parks the goal.  With
    ``line_key`` the record belongs to one review line (task+gate): a
    parked line refuses with ``path_switch_required`` and the target-level
    path fields are untouched.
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
                config=config, usage_source=usage_source,
                line_key=line_key)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _parked_line_for_record(artifact, line_key, task_ref):
    """FIX-690 §3.1 record granularity: exact by line, conservative by task."""
    path_state = _as_path_state(artifact)
    parked = goal_field_dict(
        path_state, "line_parked", "path_state.line_parked", default={})
    line_key = str(line_key or "").strip()
    if line_key:
        return line_key if line_key in parked else None
    task_ref = str(task_ref or "").strip()
    if not task_ref:
        # Adapter source (no task, no gate): no line attribution — the
        # usage record is a target-level public record and is allowed.
        return None
    for key in parked:
        if _line_key_parts(key)[0] == task_ref:
            return key
    return None


def _record_execution_locked(goal, path, *, rounds, tokens, seconds,
                             cost, in_flight, task_ref, governance_dir,
                             config, usage_source="manual", artifact=None,
                             progress=None, include_acceptance=False,
                             line_key=None):
    """The record body — caller holds the artifact target lock.

    DSH calls this lock-internal function directly, so the GoalFieldError
    closure lives here as well as in the public wrapper.
    """
    try:
        return _record_execution_locked_impl(
            goal, path, rounds=rounds, tokens=tokens, seconds=seconds,
            cost=cost, in_flight=in_flight, task_ref=task_ref,
            governance_dir=governance_dir, config=config,
            usage_source=usage_source, artifact=artifact, progress=progress,
            include_acceptance=include_acceptance, line_key=line_key)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))


def _record_execution_locked_impl(goal, path, *, rounds, tokens, seconds,
                                  cost, in_flight, task_ref,
                                  governance_dir, config,
                                  usage_source="manual", artifact=None,
                                  progress=None, include_acceptance=False,
                                  line_key=None):
    """The record body — caller holds the artifact target lock."""
    working, original, err = _begin_goal_mutation(
        path, goal, config or DEFAULT_BUDGET_CONFIG, artifact=artifact)
    if err is not None:
        return err
    artifact = working
    _rules_version_disclosure(artifact)
    bound = "intent_sha256" in artifact
    path_state = _as_path_state(artifact)
    current_state = goal_field_str(artifact, "state", "state", default="")
    budget_config_map = goal_field_dict(
        artifact, "budget_config", "budget_config", default={})
    artifact_task_ref = goal_field_str(
        artifact, "task_ref", "task_ref", default="")

    def refusal_row(kind):
        history = goal_field_list(
            path_state, "refusal_history", "path_state.refusal_history",
            default=[])
        history.append({
            "kind": kind,
            "state": goal_field_str(
                artifact, "state", "state", default=""),
            "at": _now_iso(),
        })
        path_state["refusal_history"] = history
        refusals = goal_field_int(
            path_state, "refusals", "path_state.refusals", default=0)
        path_state["refusals"] = refusals + 1

    def refuse_state(code, kind):
        attempts = goal_field_list(
            artifact, "unauthorized_attempts", "unauthorized_attempts",
            default=[])
        attempts.append({
            "kind": kind,
            "state": goal_field_str(
                artifact, "state", "state", default=""),
            "at": _now_iso(), "in_flight": bool(in_flight),
        })
        artifact["unauthorized_attempts"] = attempts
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
                          "仅用户经 goal-bridge --action ruling --decision … "
                          "--authorized-by DEC-<n> 授权可恢复（authorized_by "
                          "must be an existing user decision DEC-<n> naming "
                          "this goal）",
        }[code]
        return _commit_goal_artifact(
            path, artifact, lambda: _error(code, detail), original=original)

    # Outcome arrival / parked / switch-pending checks come FIRST (2.1 第 1 条).
    accepted_already = False
    accepted_reason = None
    if bound and current_state in ("RUNNING", "PARKED"):
        if progress is None:
            progress = _progress_snapshot(artifact, goal, governance_dir)
        if current_state == "PARKED":
            handoff = goal_field_nullable(
                path_state, "handoff", "path_state.handoff",
                kind="dict", default=None) or {}
            accepted_marker = goal_field_nullable(
                handoff, "accepted_at_park", "path_state.handoff.accepted_at_park",
                kind="dict", default=None)
            if _accepted_after_marker(
                    progress, accepted_marker,
                    field_base="path_state.handoff.accepted_at_park",
                    artifact_path=str(path)):
                _resume_from_park(artifact, progress)
                accepted_already = True
                accepted_reason = "accepted_after_park"
            else:
                refusal_row("execution")
                return _commit_goal_artifact(
                    path, artifact,
                    lambda: (_tree_tail_pending_error(goal)
                             if _goal_tree_stop_pending(artifact)
                             else _goal_parked_error(
                                 artifact, governance_dir=governance_dir)),
                    original=original)
        elif goal_field_bool(
                path_state, "switch_pending", "path_state.switch_pending",
                default=False):
            pending = goal_field_nullable(
                path_state, "pending_switch", "path_state.pending_switch",
                kind="dict", default=None) or {}
            accepted_marker = goal_field_nullable(
                pending, "accepted_at_trigger",
                "path_state.pending_switch.accepted_at_trigger",
                kind="dict", default=None)
            if _accepted_after_marker(
                    progress, accepted_marker,
                    field_base="path_state.pending_switch.accepted_at_trigger",
                    artifact_path=str(path)):
                _cancel_switch_by_progress(artifact, progress)
                accepted_already = True
                accepted_reason = "accepted_after_trigger"
            else:
                refusal_row("execution")
                return _commit_goal_artifact(
                    path, artifact,
                    lambda: (_tree_tail_pending_error(goal)
                             if _goal_tree_stop_pending(artifact)
                             else _path_switch_error(
                                 artifact, governance_dir=governance_dir)),
                    original=original)
    state = goal_field_str(artifact, "state", "state", default="")
    if state == "DRAINING" and not in_flight:
        return refuse_state(CODE_DRAINING, "execution")
    if state == "CHECKPOINTED":
        return refuse_state(CODE_SCOPE_RULING_REQUIRED, "execution")
    if state == "BLOCKED":
        return refuse_state(CODE_BLOCKED, "execution")

    # FIX-690 §3.1 (RD-K2-M-5): a parked review line refuses its own
    # records only — other lines and the target-level public records stay
    # open.  A CLI record without --gate is conservatively refused for the
    # whole task; an adapter record (no task, no line) is allowed.
    if state == "RUNNING":
        parked_line = _parked_line_for_record(artifact, line_key, task_ref)
        if parked_line is not None:
            refusal_row("execution")
            if _goal_tree_stop_pending(artifact):
                return _commit_goal_artifact(
                    path, artifact, lambda: _tree_tail_pending_error(goal),
                    original=original)

            def build_parked_line_response():
                from governance_readers import render_goal_parked_guidance
                parked_map = goal_field_dict(
                    path_state, "line_parked", "path_state.line_parked",
                    default={})
                entry = goal_field_dict(
                    parked_map, parked_line,
                    "path_state.line_parked[{0!r}]".format(parked_line),
                    default={})
                handoff = goal_field_dict(
                    entry, "handoff",
                    "path_state.line_parked[{0!r}].handoff".format(parked_line),
                    default={})
                judgment = goal_path_switch_judgment(
                    artifact, line_key=parked_line,
                    governance_dir=governance_dir,
                    artifact_path=str(path),
                    view=_goal_path_artifact_view(
                        artifact, artifact_path=str(path)))
                line_judgment = (judgment.get("lines") or {}).get(
                    parked_line) or {}
                guidance = render_goal_parked_guidance(
                    goal_id=str(goal_field_optional_str(
                        artifact, "goal_id", "goal_id") or goal),
                    line_key=parked_line,
                    trigger_id=goal_field_optional_str(
                        entry, "trigger_id",
                        "path_state.line_parked[{0!r}].trigger_id".format(
                            parked_line))
                    or goal_field_optional_str(
                        handoff, "trigger_id",
                        "path_state.line_parked[{0!r}].handoff.trigger_id"
                        .format(parked_line)),
                    trigger_review=goal_field_optional_str(
                        handoff, "trigger_review",
                        "path_state.line_parked[{0!r}].handoff.trigger_review"
                        .format(parked_line)) or "",
                    judgment=line_judgment)
                return _error(
                    CODE_PATH_SWITCH_REQUIRED,
                    "审查线 {0} 已停放：该线的 record 被拒（其他线照常）；"
                    "{1}".format(parked_line, guidance["text"]),
                    line_key=parked_line,
                    line_parked=entry,
                    command=guidance["command"],
                )

            return _commit_goal_artifact(
                path, artifact, build_parked_line_response, original=original)

    # Merge measurements into the persisted usage (max lower bound).
    measurements = {"rounds": rounds, "tokens": tokens,
                    "wall_clock": seconds, "cost": cost}
    if bound:
        try:
            used = _bound_usage(artifact)
            for dimension, value in measurements.items():
                if value is not None:
                    if dimension not in budget_config_map:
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
                              config=budget_config_map)
        used = {}
        usage_updated = measurements

    if bound and in_flight and task_ref and task_ref != artifact_task_ref:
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
        watermark = _goal_watermark(artifact, default=None)
        baseline = watermark is None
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
            current["work_rounds"] = goal_field_int(
                current, "work_rounds", "path_state.paths[].work_rounds",
                default=0) + round_delta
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
        current_field = "path_state.paths[{0!r}]".format(
            goal_field_optional_str(
                current, "path_id", "path_state.paths[].path_id"))
        trigger_map = goal_field_dict(
            current, "budget_triggered",
            current_field + ".budget_triggered", default={})
        for dimension in _BUDGET_LINE_DIMENSIONS:
            if dimension not in config_effective:
                continue
            line = float(_goal_path_budget_value(
                current, "budget_lines", dimension, current_field,
                default=0.0))
            value = _usage_values(artifact).get(dimension)
            if value is not None and value >= line:
                advisory.append(dimension)
                if not goal_field_bool(
                        trigger_map, dimension,
                        "{0}.budget_triggered[{1!r}]".format(
                            current_field, dimension),
                        default=False):
                    trigger_map[dimension] = True
                    current["budget_triggered"] = trigger_map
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
            if goal_field_bool(
                    path_state, "path_has_accepted",
                    "path_state.path_has_accepted", default=False):
                review = {"result": "continue",
                          "reason": "budget_line_with_progress",
                          "trigger_id": None}
            else:
                review = _path_trigger(
                    artifact, "budget_line_no_result:" + ",".join(sorted(triggered_now)),
                    advisory, progress=progress)
        elif _goal_no_result_streak(artifact) >= PATH_STAGNATION_ROUNDS:
            review = _path_trigger(artifact, "stagnation", advisory, progress=progress)
        else:
            review = {"result": "continue", "reason": "ok", "trigger_id": None}

        def build_running_snapshot():
            view = _goal_path_artifact_view(
                artifact, artifact_path=str(path))
            _, view_ps = view
            line_review = _line_review_summary(
                artifact, artifact_path=str(path), view=view)
            artifact_snapshot = {
                "goal_id": goal, "allowed": True,
                "state": goal_field_str(
                    artifact, "state", "state", default=""),
                "zones": judged["zones"], "progress": {
                    "status": status,
                    "visible": bool(progress.get("visible")),
                    "rounds_delta": round_delta,
                },
                "path_review": {
                    **review,
                    "menu": list(SWITCH_MENU),
                    "advisory_dimensions": advisory,
                    "path_budget": _path_budget_summary(
                        artifact, artifact_path=str(path), view=view),
                    "line_review": line_review,
                },
                "path_budget": _path_budget_summary(
                    artifact, artifact_path=str(path), view=view),
                "path_state": _progress_summary(
                    artifact, artifact_path=str(path), view=view),
                "progress_summary": _progress_summary(
                    artifact, artifact_path=str(path), view=view),
                "artifact_revision": _goal_revision_value(
                    artifact, artifact_path=str(path)),
                "current_path_id": goal_field_optional_str(
                    view_ps, "current_path_id", "path_state.current_path_id",
                    artifact_path=str(path)),
                "disclosures": _source_disclosures(artifact),
            }
            if include_acceptance:
                artifact_snapshot["_acceptance"] = progress.get("delivery_verdict")
            artifact_snapshot["path_review"]["disclosures"] = list(
                artifact_snapshot["disclosures"])
            for line_key in line_review["line_pending"]:
                marker = "LINE_PENDING:{0}".format(line_key)
                if marker not in artifact_snapshot["disclosures"]:
                    artifact_snapshot["disclosures"].append(marker)
                    artifact_snapshot["path_review"]["disclosures"].append(marker)
            for line_key in line_review["line_parked"]:
                marker = "LINE_PARKED:{0}".format(line_key)
                if marker not in artifact_snapshot["disclosures"]:
                    artifact_snapshot["disclosures"].append(marker)
                    artifact_snapshot["path_review"]["disclosures"].append(marker)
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
            # Re-project status keys after the transition, BEFORE the save.
            artifact_snapshot["state"] = goal_field_str(
                artifact, "state", "state", default="")
            artifact_snapshot["path_state"] = _progress_summary(
                artifact, artifact_path=str(path), view=view)
            artifact_snapshot["progress_summary"] = _progress_summary(
                artifact, artifact_path=str(path), view=view)
            artifact_snapshot["current_path_id"] = goal_field_optional_str(
                view_ps, "current_path_id", "path_state.current_path_id",
                artifact_path=str(path))
            artifact_snapshot["path_budget"] = _path_budget_summary(
                artifact, artifact_path=str(path), view=view)
            artifact_snapshot["path_review"]["path_budget"] = _path_budget_summary(
                artifact, artifact_path=str(path), view=view)
            return artifact_snapshot

        return _commit_goal_artifact(
            path, artifact, build_running_snapshot, original=original)

    # Legacy DRAINING in-flight continuation: record usage, stay DRAINING.
    def build_legacy_response():
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        _, view_ps = view
        return {
            "goal_id": goal, "allowed": True,
            "state": goal_field_str(artifact, "state", "state", default=""),
            "zones": judged["zones"],
            "path_review": {
                "result": "continue", "reason": "legacy_in_flight",
                "menu": list(SWITCH_MENU), "trigger_id": None,
                "advisory_dimensions": [],
                "path_budget": _path_budget_summary(
                    artifact, artifact_path=str(path), view=view)},
            "path_budget": _path_budget_summary(
                artifact, artifact_path=str(path), view=view),
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
            "artifact_revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "current_path_id": goal_field_optional_str(
                view_ps, "current_path_id", "path_state.current_path_id",
                artifact_path=str(path)),
        }

    return _commit_goal_artifact(
        path, artifact, build_legacy_response, original=original)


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
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _write_checkpoint_locked(goal, path, *, task_ref, obligations,
                             governance_dir, config, rules_version, artifact=None):
    """The checkpoint body — caller holds the artifact lock."""
    working, original, err = _begin_goal_mutation(
        path, goal, config or DEFAULT_BUDGET_CONFIG, artifact=artifact)
    if err is not None:
        return err
    artifact = working
    state_value = goal_field_str(artifact, "state", "state", default="")
    already = state_value == "CHECKPOINTED"
    bound = "intent_sha256" in artifact
    checkpoint_materialized = goal_field_bool(
        artifact, "checkpoint_materialized", "checkpoint_materialized",
        default=False)
    retry = (bound and state_value in ("CHECKPOINTED", "BLOCKED")
             and checkpoint_materialized)
    if bound:
        try:
            if obligations is not None:
                obligations = list(obligations)
                _validate_obligations(obligations)
        except (TypeError, ValueError) as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        if retry and ((task_ref and task_ref != goal_field_str(
                artifact, "task_ref", "task_ref", default=""))
                      or (obligations is not None and obligations != goal_field_list(
                          artifact, "obligations", "obligations", default=[]))):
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
            artifact["checkpoint_materialized"] = state_value in ("CHECKPOINTED", "BLOCKED")
    if retry:
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        _, view_ps = view
        return {
            "goal_id": goal, "state": state_value,
            "revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "artifact_path": str(path),
            "budget_consumption": goal_field_dict(
                artifact, "budget_consumption", "budget_consumption",
                artifact_path=str(path), default={}),
            "path_budget": _path_budget_summary(
                artifact, artifact_path=str(path), view=view),
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
            "path_state": view_ps,
        }

    def build_checkpoint_response():
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        _, view_ps = view
        return {
            "goal_id": goal,
            "state": goal_field_str(artifact, "state", "state", default=""),
            "revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "artifact_path": str(path),
            "budget_consumption": goal_field_dict(
                artifact, "budget_consumption", "budget_consumption",
                artifact_path=str(path), default={}),
            "path_budget": _path_budget_summary(
                artifact, artifact_path=str(path), view=view),
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
            "path_state": view_ps,
        }

    return _commit_goal_artifact(
        path, artifact, build_checkpoint_response, original=original)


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
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _write_checkpoint_locked_legacy(goal, path, *, task_ref, obligations,
                                    governance_dir, config, rules_version,
                                    artifact=None):
    working, original, err = _begin_goal_mutation(
        path, goal, config or DEFAULT_BUDGET_CONFIG, artifact=artifact)
    if err is not None:
        return err
    artifact = working
    state_value = goal_field_str(artifact, "state", "state", default="")
    already = state_value == "CHECKPOINTED"
    bound = "intent_sha256" in artifact
    checkpoint_materialized = goal_field_bool(
        artifact, "checkpoint_materialized", "checkpoint_materialized",
        default=False)
    retry = (bound and state_value in ("CHECKPOINTED", "BLOCKED")
             and checkpoint_materialized)
    if bound:
        try:
            if obligations is not None:
                obligations = list(obligations)
                _validate_obligations(obligations)
        except (TypeError, ValueError) as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        if retry and ((task_ref and task_ref != goal_field_str(
                artifact, "task_ref", "task_ref", default=""))
                      or (obligations is not None and obligations != goal_field_list(
                          artifact, "obligations", "obligations", default=[]))):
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
        if goal_field_str(artifact, "state", "state", default="") == "RUNNING":
            _transition(artifact, "danger_zone", note="explicit checkpoint")
        if goal_field_str(artifact, "state", "state", default="") == "DRAINING":
            _transition(artifact, "drained", note="explicit checkpoint")
        if bound or (
                goal_field_str(artifact, "state", "state", default="")
                == "CHECKPOINTED" and not already):
            _increment_goal_revision(artifact, artifact_path=str(path))
        if bound:
            artifact["checkpoint_materialized"] = True

        def build_legacy_checkpoint_response():
            return {
                "goal_id": goal,
                "state": goal_field_str(artifact, "state", "state", default=""),
                "revision": _goal_revision_value(
                    artifact, artifact_path=str(path)),
                "artifact_path": str(path),
                "scope_ruling_options": list(_LEGACY_SCOPE_RULING_OPTIONS),
                "ask_contract": _LEGACY_ASK_CONTRACT,
                "budget_consumption": goal_field_dict(
                    artifact, "budget_consumption", "budget_consumption",
                    artifact_path=str(path), default={}),
            }

        return _commit_goal_artifact(
            path, artifact, build_legacy_checkpoint_response, original=original)
    return {
        "goal_id": goal,
        "state": state_value,
        "revision": _goal_revision_value(artifact, artifact_path=str(path)),
        "artifact_path": str(path),
        "scope_ruling_options": list(_LEGACY_SCOPE_RULING_OPTIONS),
        "ask_contract": _LEGACY_ASK_CONTRACT,
        "budget_consumption": goal_field_dict(
            artifact, "budget_consumption", "budget_consumption",
            artifact_path=str(path), default={}),
    }


def _apply_new_limits_legacy(artifact, new_limits):
    if not new_limits:
        return
    config = goal_field_dict(
        artifact, "budget_config", "budget_config", default={})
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
    history = goal_field_list(
        artifact, "scope_ruling_history", "scope_ruling_history", default=[])
    history.append(dict(ruling))
    artifact["scope_ruling_history"] = history


def _apply_new_limits(artifact, new_limits):
    if not new_limits:
        return
    new_limits = _normalized_limits(new_limits)
    config = goal_field_dict(
        artifact, "budget_config", "budget_config", default={})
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
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_ruling_locked(goal, path, *, decision, authorized_by,
                          new_limits, rules_version):
    working, original, err = _begin_goal_mutation(path, goal, None)
    if err is not None:
        return err
    artifact = working

    current_rules = goal_field_str(
        artifact, "rules_version", "rules_version", default="")
    rules_changed = bool(rules_version
                         and str(rules_version) != current_rules)

    state = goal_field_str(artifact, "state", "state", default="")
    path_state = _as_path_state(artifact)

    def build_ruling_response(final_state=None):
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        return {
            "goal_id": goal,
            "state": (final_state if final_state is not None else
                      goal_field_str(artifact, "state", "state", default="")),
            "decision": decision,
            "rules_version_changed": rules_changed,
            "revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
        }

    def refuse_resume(detail):
        attempts = goal_field_list(
            artifact, "unauthorized_attempts", "unauthorized_attempts",
            default=[])
        attempts.append({
            "kind": "resume",
            "state": goal_field_str(artifact, "state", "state", default=""),
            "at": _now_iso(), "decision": decision,
        })
        artifact["unauthorized_attempts"] = attempts
        return _commit_goal_artifact(
            path, artifact,
            lambda: _error(CODE_UNAUTHORIZED_RESUME, detail),
            original=original)

    def authorize_resume():
        """FIX-690 §3.4 — authorized_by must be a real user decision row."""
        verdict = verify_user_decision(
            authorized_by, governance_dir=Path(path).parent.parent,
            scope_token=goal,
            task_ref=goal_field_str(
                artifact, "task_ref", "task_ref", default=""))
        if verdict["ok"]:
            return None
        return refuse_resume(
            "unauthorized_resume: authorized_by must be an existing user "
            "decision DEC-<n> naming this goal ({0})".format(
                verdict["reason"]))

    if decision != "abort" and _goal_tree_stop_pending(artifact):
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
                         current_rules, rules_version),
                rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        return _commit_goal_artifact(
            path, artifact, lambda: build_ruling_response(),
            original=original)

    resume_direction = decision in ("continue", "extend-budget")
    if state == "RUNNING" and goal_field_bool(
            path_state, "switch_pending", "path_state.switch_pending",
            default=False) and resume_direction:
        if not str(authorized_by or "").strip():
            return refuse_resume(
                "当前路径待换：优先 goal-bridge --action path-switch；仅用户"
                "主动继续原路径需 --action ruling --authorized-by DEC-<n>"
                "（authorized_by must be an existing user decision DEC-<n> "
                "naming this goal；未授权尝试已留痕）")
        denied = authorize_resume()
        if denied is not None:
            return denied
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
        recovered_revision = _increment_goal_revision(
            artifact, artifact_path=str(path))
        path_state["last_recovery_revision"] = recovered_revision
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure — mid-session hot "
                                 "upgrade stays forbidden, DEC-330)".format(
                                     current_rules, rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        return _commit_goal_artifact(
            path, artifact, lambda: build_ruling_response(),
            original=original)

    if state == "PARKED" and resume_direction:
        if not str(authorized_by or "").strip():
            return refuse_resume(
                "目标停放（PARKED）恢复需用户授权；优先 --action path-switch，"
                "仅用户主动继续原路径需 --action ruling --authorized-by "
                "DEC-<n>（authorized_by must be an existing user decision "
                "DEC-<n> naming this goal；未授权尝试已留痕）")
        denied = authorize_resume()
        if denied is not None:
            return denied
        try:
            _apply_new_limits(artifact, new_limits)
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        _record_scope_ruling(artifact, decision, authorized_by, new_limits)
        _transition(artifact, "authorized_resume",
                    note="user ruling: {0} by {1}".format(decision, authorized_by))
        path_state["parked"] = False
        handoff = goal_field_nullable(
            path_state, "handoff", "path_state.handoff",
            kind="dict", default=None)
        if handoff is not None:
            handoff_history = goal_field_list(
                path_state, "handoff_history", "path_state.handoff_history",
                default=[])
            handoff_history.append(handoff)
            path_state["handoff_history"] = handoff_history
        path_state["handoff"] = None
        _reopen_current_path_window(artifact)
        recovered_revision = _increment_goal_revision(
            artifact, artifact_path=str(path))
        path_state["last_recovery_revision"] = recovered_revision
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        return _commit_goal_artifact(
            path, artifact, lambda: build_ruling_response(),
            original=original)

    if state == "CHECKPOINTED":
        if (decision != "abort"
                and not str(authorized_by or "").strip()):
            return refuse_resume(
                "旧记录 CHECKPOINTED 不再等用户范围裁决：请用 goal-bridge "
                "--action path-switch 登记新路径恢复 RUNNING（无需 "
                "--authorized-by）；仅用户主动覆盖时用 --action ruling "
                "--decision {0} --authorized-by DEC-<n>（authorized_by must "
                "be an existing user decision DEC-<n> naming this goal；"
                "未授权尝试已留痕）"
                .format(decision))
        # FIX-690 §3.4/§3.6: the legacy CHECKPOINTED override is the same
        # user-authorized resume — it takes the same DEC-<n> verification
        # (the design's entry list names the other three branches; leaving
        # this one on an arbitrary string would keep the same bypass open).
        denied = authorize_resume()
        if denied is not None:
            return denied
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
        recovered_revision = _increment_goal_revision(
            artifact, artifact_path=str(path))
        path_state["last_recovery_revision"] = recovered_revision
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure)".format(
                                current_rules, rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        return _commit_goal_artifact(
            path, artifact, lambda: build_ruling_response(),
            original=original)

    if state == "BLOCKED":
        if (decision not in AUTHORIZED_DECISIONS
                or not str(authorized_by or "").strip()):
            return refuse_resume(
                "BLOCKED 目标的续跑未获用户授权——decision={0!r} "
                "authorized_by={1!r}；合法路径：仅用户经 --action ruling "
                "--decision reduce-scope/extend-budget/continue "
                "--authorized-by DEC-<n> 授权恢复（authorized_by must be an "
                "existing user decision DEC-<n> naming this goal；未授权尝试"
                "已留痕；不要用 path-switch 绕过）".format(decision, authorized_by))
        denied = authorize_resume()
        if denied is not None:
            return denied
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
        handoff = goal_field_nullable(
            path_state, "handoff", "path_state.handoff",
            kind="dict", default=None)
        if handoff is not None:
            handoff_history = goal_field_list(
                path_state, "handoff_history", "path_state.handoff_history",
                default=[])
            handoff_history.append(handoff)
            path_state["handoff_history"] = handoff_history
        path_state["handoff"] = None
        _reopen_current_path_window(artifact)
        recovered_revision = _increment_goal_revision(
            artifact, artifact_path=str(path))
        path_state["last_recovery_revision"] = recovered_revision
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        return _commit_goal_artifact(
            path, artifact, lambda: build_ruling_response("RUNNING"),
            original=original)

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
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _record_ruling_locked_legacy(goal, path, *, decision, authorized_by,
                                 new_limits, rules_version):
    working, original, err = _begin_goal_mutation(path, goal, None)
    if err is not None:
        return err
    artifact = working

    current_rules = goal_field_str(
        artifact, "rules_version", "rules_version", default="")
    rules_changed = bool(rules_version
                         and str(rules_version) != current_rules)
    state = goal_field_str(artifact, "state", "state", default="")
    path_state = _as_path_state(artifact)

    if decision != "abort" and _goal_tree_stop_pending(artifact):
        return _error(CODE_SCOPE_RULING_REQUIRED,
                      "finish recording the stopped DSH goal tree's settled tail")
    if ("intent_sha256" in artifact and decision == "reduce-scope"
            and str(authorized_by or "").strip()):
        return _error(CODE_SCHEMA_VIOLATION,
                      "bound intent cannot change; bind an explicitly new goal")

    if state == "CHECKPOINTED":
        if (decision != "abort" and not str(authorized_by or "").strip()):
            attempts = goal_field_list(
                artifact, "unauthorized_attempts",
                "unauthorized_attempts", default=[])
            attempts.append({
                "kind": "resume", "state": "CHECKPOINTED",
                "at": _now_iso(), "decision": decision,
            })
            artifact["unauthorized_attempts"] = attempts
            return _commit_goal_artifact(
                path, artifact,
                lambda: _error(
                    CODE_UNAUTHORIZED_RESUME,
                    "CHECKPOINTED 恢复方向裁决（{0}）未获授权——authorized_by "
                    "为空；范围裁决 MUST 经用户（AskUserQuestion 呈现四选项后"
                    "带 --authorized-by 记录——禁静默续跑，与 BLOCKED 面对称；"
                    "未授权尝试已留痕）".format(decision)),
                original=original)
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
            _increment_goal_revision(artifact, artifact_path=str(path))
            if "intent_sha256" in artifact:
                artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(
                artifact, "rules_version_changed",
                note="{0} -> {1} (loud disclosure — mid-session hot "
                     "upgrade stays forbidden, DEC-330)".format(
                         current_rules, rules_version),
                rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        return _commit_goal_artifact(
            path, artifact,
            lambda: {"goal_id": goal,
                     "state": goal_field_str(artifact, "state", "state", default=""),
                     "decision": decision,
                     "rules_version_changed": rules_changed,
                     "revision": _goal_revision_value(
                         artifact, artifact_path=str(path))},
            original=original)

    if state == "BLOCKED":
        if (decision not in AUTHORIZED_DECISIONS
                or not str(authorized_by or "").strip()):
            attempts = goal_field_list(
                artifact, "unauthorized_attempts",
                "unauthorized_attempts", default=[])
            attempts.append({
                "kind": "resume", "state": "BLOCKED",
                "at": _now_iso(), "decision": decision,
            })
            artifact["unauthorized_attempts"] = attempts
            return _commit_goal_artifact(
                path, artifact,
                lambda: _error(
                    CODE_UNAUTHORIZED_RESUME,
                    "BLOCKED 目标的续跑未获授权——decision={0!r} "
                    "authorized_by={1!r}；回滚面（{2}=off）只要求非空署名："
                    "--decision reduce-scope/extend-budget/continue "
                    "--authorized-by <用户署名>（恢复桥后按决定台账核对 DEC-<n>；"
                    "未授权尝试已留痕）".format(
                        decision, authorized_by, DISABLE_ENV_VAR)),
                original=original)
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
        _increment_goal_revision(artifact, artifact_path=str(path))
        if "intent_sha256" in artifact:
            artifact["checkpoint_materialized"] = False
        if rules_changed:
            _append_history(artifact, "rules_version_changed",
                            note="{0} -> {1} (loud disclosure)".format(
                                current_rules, rules_version),
                            rules_version_changed=True)
            artifact["rules_version"] = str(rules_version)
        return _commit_goal_artifact(
            path, artifact,
            lambda: {"goal_id": goal, "state": "RUNNING",
                     "decision": decision,
                     "rules_version_changed": rules_changed,
                     "revision": _goal_revision_value(
                         artifact, artifact_path=str(path))},
            original=original)

    return _error(
        CODE_ILLEGAL_TRANSITION,
        "goal {0!r} is {1} — a ruling applies to CHECKPOINTED (scope "
        "ruling) or BLOCKED (authorized resume) states only".format(
            goal, state))


def _legacy_recovery_token(artifact) -> str:
    return "recovery:{0}:{1}:{2}".format(
        goal_field_str(artifact, "state", "state", default=""),
        goal_field_str(artifact, "goal_id", "goal_id", default=""),
        _goal_revision_value(artifact))


def record_path_switch(goal_id, *, path_id, switch_type, idea,
                       stagnation_evidence, unresolved_findings="",
                       line_key=None, governance_dir, state_dir=None,
                       timeout_seconds=10.0) -> dict:
    """Register a new tried path after a trigger / legacy recovery.

    ``unresolved_findings`` is required (FIX-690 §2.1): the unresolved
    findings ride into the new approach's first review round.  With
    ``line_key`` the registration is line-level (review limit); without it
    the target-level switch_pending/PARKED/legacy behavior is unchanged.
    """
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
                unresolved_findings=unresolved_findings,
                line_key=line_key, governance_dir=governance_dir)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _line_record_evidence(trigger_review, trigger_id, switch_type, line_key,
                          unresolved_findings, index):
    return ("machine evidence: reason={0}; trigger_id={1}; "
            "trigger_review={2}; switch_type={3}; line_key={4}; "
            "line_switch_index={5}; unresolved_findings={6}").format(
                LINE_TRIGGER_SOURCE, trigger_id, trigger_review,
                switch_type, line_key, index, unresolved_findings)


def _record_line_path_switch_locked(goal, path, *, path_id, switch_type,
                                    idea, stagnation_evidence,
                                    unresolved_findings, line_key,
                                    governance_dir):
    """FIX-690 §2.2/§3.1/§3.3 — the line-level path registration.

    The ledger is the source of truth: the entry recomputes the markers
    first (so a failed trigger/pass hook is repaired here), then validates
    the trigger round, the new information (parked lines only), the menu
    and the idea against THIS line's history.  It writes only
    ``line_paths``/``line_pending``/``line_parked``/``line_switch_index``
    — the target-level path fields are untouched.
    """
    working, original, err = _begin_goal_mutation(path, goal, None)
    if err is not None:
        return err
    artifact = working
    # K-04: the line key's task part must equal this artifact's task_ref —
    # a line key naming another task would write state on the wrong line,
    # and a goal WITHOUT a task_ref has no line-level mechanism at all
    # (design §1.4: such a goal uses the task-level line).  Both are
    # refused.
    line_task, _line_gate = _line_key_parts(line_key)
    artifact_task_ref = goal_field_str(
        artifact, "task_ref", "task_ref", default="")
    if not artifact_task_ref or line_task != artifact_task_ref:
        return _error(
            CODE_SCHEMA_VIOLATION,
            "line_key task part {0!r} must equal the goal's task_ref "
            "{1!r}: the line-level mechanism needs a goal that carries a "
            "task_ref (线级机制需要目标带任务号；没有任务号的工件走任务级线)"
            .format(line_task, artifact_task_ref or "(empty)"),
            line_key=line_key)
    path_state = _as_path_state(artifact)
    line_pending = _goal_path_line_pending(
        path_state, artifact_path=str(path))
    path_state["line_pending"] = line_pending
    line_parked = goal_field_dict(
        path_state, "line_parked", "path_state.line_parked", default={})
    line_index = goal_field_dict(
        path_state, "line_switch_index", "path_state.line_switch_index",
        default={})
    had_pending = line_key in line_pending
    pending_before = goal_field_dict(
        line_pending, line_key,
        "path_state.line_pending[{0!r}]".format(line_key), default={})
    pending_before_review = goal_field_optional_str(
        pending_before, "trigger_review",
        "path_state.line_pending[{0!r}].trigger_review".format(line_key))
    had_parked = line_key in line_parked
    reconciled = reconcile_line_markers(artifact, line_key,
                                        governance_dir=governance_dir,
                                        write=True)
    if not reconciled.get("ok"):
        return _error(
            CODE_SCHEMA_VIOLATION,
            "审查账本/运行台账读不出或观察轮的门归属没有结论：无法核实该线的"
            "到限轮；修复后重试（{0}）".format(reconciled.get("detail", "")),
            line_key=line_key)
    pending = goal_field_dict(
        line_pending, line_key,
        "path_state.line_pending[{0!r}]".format(line_key), default={})
    # DEC-651 / addendum-2 §3.1: a marker this reconcile created or
    # refreshed is not a gate — the caller only supplies the (recomputed)
    # limit round; the trigger id is written by this command.
    pending_review = goal_field_optional_str(
        pending, "trigger_review",
        "path_state.line_pending[{0!r}].trigger_review".format(line_key))
    marker_refreshed = (not had_pending) or (pending_review != pending_before_review)
    parked = goal_field_dict(
        line_parked, line_key,
        "path_state.line_parked[{0!r}]".format(line_key), default={})
    reentry_with_new_info = had_parked
    evidence = str(stagnation_evidence or "").strip()
    if not evidence:
        return _error(CODE_SCHEMA_VIOLATION,
                      "stagnation_evidence must be nonempty text")
    if reentry_with_new_info:
        handoff = goal_field_dict(
            parked, "handoff",
            "path_state.line_parked[{0!r}].handoff".format(line_key),
            default={})
        new_info = _referenced_new_information(
            evidence, path_state, handoff, line_key=line_key, goal=goal,
            task_ref=artifact_task_ref, governance_dir=governance_dir)
        if not new_info["ok"]:
            return _error(CODE_SCHEMA_VIOLATION, new_info["reason"],
                          line_key=line_key)
        expected_review = goal_field_optional_str(
            handoff, "trigger_review",
            "path_state.line_parked[{0!r}].handoff.trigger_review".format(
                line_key))
        expected_token = goal_field_optional_str(
            handoff, "trigger_id",
            "path_state.line_parked[{0!r}].handoff.trigger_id".format(
                line_key))
    elif had_pending:
        expected_review = pending_review
        expected_token = None if marker_refreshed else goal_field_optional_str(
            pending, "trigger_id",
            "path_state.line_pending[{0!r}].trigger_id".format(line_key))
    else:
        # No marker before the reconcile: if this reconcile created one,
        # its round is the requirement; the id is written by this command.
        expected_review = pending_review
        expected_token = None
    managed_marker = bool(expected_token)
    match = re.search(r"trigger_review=(REVIEW-[A-Za-z0-9._-]+-R\d+"
                      r"(?:-[A-Za-z0-9-]+)?)",
                      evidence)
    evidence_review = match.group(1) if match else ""
    if not evidence_review and not expected_review:
        return _error(
            CODE_SCHEMA_VIOLATION,
            "stagnation_evidence must contain trigger_review=REVIEW-...-R<n> "
            "for a line-level path-switch",
            line_key=line_key)
    if expected_review and evidence_review != expected_review:
        return _error(
            CODE_SCHEMA_VIOLATION,
            "stagnation_evidence names trigger_review={0} but this line's "
            "current marker is {1}; pass the marker's own round".format(
                evidence_review or "(missing)", expected_review),
            line_key=line_key)
    trigger_review = expected_review or evidence_review
    if managed_marker and "trigger_id={0}".format(expected_token) not in evidence:
        return _error(
            CODE_SCHEMA_VIOLATION,
            "stagnation_evidence must contain trigger_id={0}".format(
                expected_token), line_key=line_key)
    if not managed_marker:
        verified = _verify_line_limit_round(
            artifact, line_key, trigger_review,
            governance_dir=governance_dir)
        if verified is not None:
            return verified
    # N-30: the count/menu check applies only to registrations WITHOUT
    # new DEC/EVD information — otherwise a parked line could never reopen.
    if not reentry_with_new_info:
        carried = _referenced_new_information(
            evidence, path_state, {}, line_key=line_key, goal=goal,
            task_ref=artifact_task_ref, governance_dir=governance_dir)
        at_limit = (
            goal_field_int(
                line_index, line_key,
                "path_state.line_switch_index[{0!r}]".format(line_key),
                default=0) >= LINE_PARK_AFTER_SWITCHES
            or len(_line_switch_used_types(
                path_state, line_key, artifact_path=str(path)))
            >= len(SWITCH_MENU))
        if at_limit and not carried["ok"]:
            _park_line(artifact, line_key, trigger_review=trigger_review,
                       trigger_source=LINE_TRIGGER_SOURCE)

            def build_park_line_response():
                current_ps = _as_path_state(artifact)
                parked_map = goal_field_dict(
                    current_ps, "line_parked",
                    "path_state.line_parked",
                    artifact_path=str(path), default={})
                return _error(
                    CODE_SCHEMA_VIOLATION,
                    "该线换路径次数或菜单已用尽：已停放并写线级交接；"
                    "带新的用户裁决号 DEC-<n> 或新证据号 EVD-<n> 再登记"
                    "（line_key={0}）".format(line_key),
                    line_key=line_key,
                    line_parked=goal_field_dict(
                        parked_map, line_key,
                        "path_state.line_parked[{0!r}]".format(line_key),
                        artifact_path=str(path), default={}))

            return _commit_goal_artifact(
                path, artifact, build_park_line_response, original=original)
    path_id = str(path_id or "").strip()
    if not _PATH_ID_RE.fullmatch(path_id):
        return _error(CODE_SCHEMA_VIOLATION, "invalid path_id")
    existing_paths = goal_field_list(
        path_state, "paths", "path_state.paths", default=[])
    if any(goal_field_optional_str(
            item, "path_id", "path_state.paths[].path_id") == path_id
           for item in existing_paths):
        return _error(CODE_SCHEMA_VIOLATION, "path_id already exists in the goal's history")
    all_line_paths = goal_field_dict(
        path_state, "line_paths", "path_state.line_paths", default={})
    for records in all_line_paths.values():
        records = goal_field_checked(
            records, "path_state.line_paths[]", "list",
            artifact_path=str(path))
        if any(isinstance(item, dict) and goal_field_optional_str(
                item, "path_id", "path_state.line_paths[][]") == path_id
               for item in records):
            return _error(CODE_SCHEMA_VIOLATION, "path_id already exists in the goal's line history")
    token = expected_token or os.urandom(6).hex()
    fields, problem = validate_path_record_fields(
        trigger_id=token, trigger_review=trigger_review,
        switch_type=switch_type, line="goal=" + goal,
        unresolved_findings=unresolved_findings, idea=idea)
    if problem:
        return _error(CODE_SCHEMA_VIOLATION, problem, line_key=line_key)
    switch_type = fields["switch_type"]
    unresolved = fields["unresolved_findings"]
    # A parked line re-entered with new information may reuse a menu type
    # (an exhausted menu must stay reopenable, N-30); the idea comparison
    # below still forbids repeating an already tried approach.
    if not reentry_with_new_info \
            and switch_type in _line_switch_used_types(path_state, line_key):
        return _error(CODE_SCHEMA_VIOLATION,
                      "switch_type already tried on this review line")
    idea = str(idea or "").strip()
    if not idea:
        return _error(CODE_SCHEMA_VIOLATION, "idea must be nonempty text")
    normalized = _normalized_idea(idea)
    line_records = list(goal_field_list(
        all_line_paths, line_key,
        "path_state.line_paths[{0!r}]".format(line_key), default=[]))
    for item in line_records:
        goal_field_checked(
            item, "path_state.line_paths[{0!r}]".format(line_key), "dict",
            artifact_path=str(path))
    if any(_normalized_idea(goal_field_optional_str(
            item, "idea", "path_state.line_paths[].idea")) == normalized
           for item in line_records):
        return _error(CODE_SCHEMA_VIOLATION,
                      "idea repeats an already tried path on this line "
                      "(normalized comparison)")
    old_ids = [goal_field_optional_str(
        item, "path_id", "path_state.line_paths[].path_id")
        for item in line_records]
    index = goal_field_int(
        line_index, line_key,
        "path_state.line_switch_index[{0!r}]".format(line_key),
        default=0) + 1
    machine = _line_record_evidence(
        trigger_review, token, switch_type, line_key, unresolved, index)
    record = _new_line_path_record(
        artifact, line_key=line_key, path_id=path_id,
        switch_type=switch_type, idea=idea,
        stagnation_evidence=evidence + "\n" + machine,
        attempted_paths=old_ids,
        trigger_reason=LINE_TRIGGER_SOURCE, trigger_id=token,
        trigger_review=trigger_review,
        unresolved_findings=unresolved)
    line_records.append(record)
    path_state["line_paths"] = {**all_line_paths, line_key: line_records}
    path_state["line_switch_index"] = {**line_index, line_key: index}
    line_pending.pop(line_key, None)
    path_state["line_pending"] = line_pending
    if line_key in line_parked:
        line_parked.pop(line_key, None)
    path_state["line_parked"] = line_parked
    _append_history(artifact, "line_path_switch",
                    note="review_segment_limit", line_key=line_key,
                    trigger_id=token, trigger_review=trigger_review,
                    line_switch_index=index)
    _increment_goal_revision(artifact, artifact_path=str(path))
    # Design §2.2: the line registration touches neither
    # ``last_recovery_revision`` nor ``checkpoint_materialized``.

    def build_line_switch_response():
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        _, view_ps = view
        return {
            "goal_id": goal,
            "state": goal_field_str(artifact, "state", "state", default=""),
            "revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "line_key": line_key,
            "line_switch_index": index,
            "line_path": record,
            "line_pending": dict(goal_field_dict(
                path_state, "line_pending", "path_state.line_pending",
                default={})),
            "line_parked": dict(goal_field_dict(
                path_state, "line_parked", "path_state.line_parked",
                default={})),
            "path_state": view_ps,
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
        }

    return _commit_goal_artifact(
        path, artifact, build_line_switch_response, original=original)


def _verify_line_limit_round(artifact, line_key, trigger_review,
                             *, governance_dir):
    """Verify a no-marker registration's trigger round against the ledger."""
    task_id, gate = _line_key_parts(line_key)
    parsed = _review_round_number(trigger_review)
    if parsed is None:
        return _error(CODE_SCHEMA_VIOLATION,
                      "trigger_review must be REVIEW-<task>-R<n> "
                      "(got {0!r})".format(trigger_review))
    try:
        path_state = _as_path_state(artifact)
        line_paths_map = goal_field_dict(
            path_state, "line_paths", "path_state.line_paths", default={})
        window = review_path_window(
            task_id, gate, governance_dir=governance_dir,
            line_paths=goal_field_list(
                line_paths_map, line_key,
                "path_state.line_paths[{0!r}]".format(line_key), default=[]))
    except (OSError, ValueError) as exc:
        return _error(CODE_SCHEMA_VIOLATION,
                      "审查账本/运行台账读不出或观察轮的门归属没有结论：{0}"
                      .format(exc))
    if not window.get("ok"):
        return _error(CODE_SCHEMA_VIOLATION,
                      "审查账本/运行台账读不出或观察轮的门归属没有结论：{0}"
                      .format(window.get("detail", "")))
    for row in window["events"]:
        if row.get("review_id") == trigger_review or row.get("round") == parsed:
            if row.get("limit"):
                return None
            break
    return _error(
        CODE_SCHEMA_VIOLATION,
        "stagnation_evidence 引用的不是本线的到限轮：{0} 不是 NEEDS_CHANGE "
        "到 M+1 轮或 BLOCKED（无 awaiting_user）".format(trigger_review),
        line_key=line_key)


def _record_path_switch_locked(goal, path, *, path_id, switch_type, idea,
                               stagnation_evidence, unresolved_findings="",
                               line_key=None, governance_dir):
    working, original, err = _begin_goal_mutation(path, goal, None)
    if err is not None:
        return err
    artifact = working
    path_state = _as_path_state(artifact)
    state = goal_field_str(artifact, "state", "state", default="")
    pending = goal_field_nullable(
        path_state, "pending_switch", "path_state.pending_switch",
        kind="dict", default=None) or {}
    handoff = goal_field_nullable(
        path_state, "handoff", "path_state.handoff",
        kind="dict", default=None) or {}
    switch_pending = goal_field_bool(
        path_state, "switch_pending", "path_state.switch_pending",
        default=False)
    legacy = state in ("DRAINING", "CHECKPOINTED")
    line_key = str(line_key or "").strip()
    if line_key and not _LINE_KEY_RE.fullmatch(line_key):
        return _error(CODE_SCHEMA_VIOLATION,
                      "invalid line_key: {0!r} (expected <task>:<gate>)"
                      .format(line_key))
    if _goal_tree_stop_pending(artifact):
        return _error(
            CODE_TREE_TAIL_PENDING,
            "DSH 树尾部尚未结算：先由宿主自动 tree-settle 完成尾部，再登记 path-switch")
    allowed = ((state == "RUNNING" and switch_pending)
               or state == "PARKED" or legacy
               or (state == "RUNNING" and line_key))
    if not allowed:
        return _error(CODE_ILLEGAL_TRANSITION,
                      "path-switch applies to switch_pending RUNNING, PARKED, "
                      "or legacy DRAINING/CHECKPOINTED (state={0})".format(state))
    if line_key:
        if state != "RUNNING":
            return _error(
                CODE_ILLEGAL_TRANSITION,
                "line-level path-switch applies to a RUNNING goal "
                "(state={0}); recover the target path first".format(state))
        return _record_line_path_switch_locked(
            goal, path, path_id=path_id, switch_type=switch_type,
            idea=idea, stagnation_evidence=stagnation_evidence,
            unresolved_findings=unresolved_findings, line_key=line_key,
            governance_dir=governance_dir)
    path_id = str(path_id or "").strip()
    if not _PATH_ID_RE.fullmatch(path_id):
        return _error(CODE_SCHEMA_VIOLATION, "invalid path_id")
    paths_list = goal_field_list(
        path_state, "paths", "path_state.paths", default=[])
    if any(goal_field_optional_str(
            item, "path_id", "path_state.paths[].path_id") == path_id
           for item in paths_list):
        return _error(CODE_SCHEMA_VIOLATION, "path_id already exists in the goal's history")
    switch_type = str(switch_type or "").strip()
    if switch_type not in _SWITCH_IDS:
        return _error(CODE_SCHEMA_VIOLATION,
                      "switch_type must be one of {0}".format(list(_SWITCH_IDS)))
    empty_segment_ids = goal_field_list(
        path_state, "empty_segment_path_ids",
        "path_state.empty_segment_path_ids", default=[])
    segment = [item for item in paths_list
               if goal_field_optional_str(
                   item, "path_id", "path_state.paths[].path_id")
               in empty_segment_ids]
    if any(goal_field_nullable(
            item, "switch_type", "path_state.paths[].switch_type",
            kind="str", default=None) == switch_type for item in segment):
        return _error(CODE_SCHEMA_VIOLATION,
                      "switch_type already tried in the current empty path segment")
    idea = str(idea or "").strip()
    if not idea:
        return _error(CODE_SCHEMA_VIOLATION, "idea must be nonempty text")
    normalized = _normalized_idea(idea)
    if any(_normalized_idea(goal_field_optional_str(
            item, "idea", "path_state.paths[].idea")) == normalized
           for item in paths_list):
        return _error(CODE_SCHEMA_VIOLATION,
                      "idea repeats an already tried path (normalized comparison)")
    evidence = str(stagnation_evidence or "").strip()
    if not evidence:
        return _error(CODE_SCHEMA_VIOLATION, "stagnation_evidence must be nonempty text")
    if switch_pending:
        token = goal_field_optional_str(
            pending, "trigger_id", "path_state.pending_switch.trigger_id")
        trigger_reason = goal_field_optional_str(
            pending, "reason", "path_state.pending_switch.reason") or "path_switch"
    elif state == "PARKED":
        token = goal_field_optional_str(
            handoff, "trigger_id", "path_state.handoff.trigger_id")
        trigger_reason = "parked_recovery"
    else:
        token = _legacy_recovery_token(artifact)
        trigger_reason = "legacy_recovery:{0}".format(state)
    if not token or "trigger_id={0}".format(token) not in evidence:
        return _error(CODE_SCHEMA_VIOLATION,
                      "stagnation_evidence must contain trigger_id={0}".format(token))
    fields, problem = validate_path_record_fields(
        trigger_id=token, switch_type=switch_type, line="goal=" + goal,
        unresolved_findings=unresolved_findings, idea=idea)
    if problem:
        return _error(CODE_SCHEMA_VIOLATION, problem)
    unresolved_findings = fields["unresolved_findings"]
    if state == "PARKED" or legacy:
        # FIX-690 §3.3/§3.6: PARKED and the legacy parked-like states
        # (DRAINING/CHECKPOINTED) require NEW user information; the count/
        # segment is not reset (no bypass by re-registration).
        new_info = _referenced_new_information(
            evidence, path_state, handoff, goal=goal,
            task_ref=goal_field_str(
                artifact, "task_ref", "task_ref", default=""),
            governance_dir=governance_dir)
        if not new_info["ok"]:
            return _error(CODE_SCHEMA_VIOLATION, new_info["reason"])

    current = _current_path(path_state)
    old_ids = [goal_field_optional_str(
        item, "path_id", "path_state.paths[].path_id")
        for item in paths_list]
    if goal_field_nullable(
            current, "ended_at", "path_state.paths[].ended_at",
            kind="str", default=None) is None:
        current["ended_at"] = _now_iso()
        current["ended_reason"] = trigger_reason
    current["stagnation_evidence"] = evidence
    if state == "PARKED":
        path_state["parked"] = False
        if handoff:
            handoff_history = goal_field_list(
                path_state, "handoff_history", "path_state.handoff_history",
                default=[])
            handoff_history.append(handoff)
            path_state["handoff_history"] = handoff_history
        path_state["handoff"] = None
    used = _usage_values(artifact)
    machine = ("machine evidence: reason={0}; no_result_streak={1}; "
               "used={2}; trigger_id={3}; unresolved_findings={4}").format(
                   trigger_reason, _goal_no_result_streak(artifact),
                   {dimension: used.get(dimension) for dimension in _BUDGET_LINE_DIMENSIONS},
                   token, unresolved_findings)
    record = _new_path_record(
        artifact, path_id=path_id, switch_type=switch_type, idea=idea,
        stagnation_evidence=evidence + "\n" + machine,
        attempted_paths=old_ids, trigger_reason=trigger_reason,
        trigger_id=token, unresolved_findings=unresolved_findings)
    paths_list.append(record)
    path_state["paths"] = paths_list
    path_state["current_path_id"] = path_id
    path_state["empty_segment_path_ids"] = list(empty_segment_ids) + [path_id]
    path_state["switch_pending"] = False
    path_state["pending_switch"] = None
    path_state["path_has_accepted"] = False
    watermark = _goal_watermark(artifact, default=None)
    if watermark is None:
        watermark = {}
        artifact["progress_watermark"] = watermark
    goal_field_int(
        watermark, "no_result_streak", "progress_watermark.no_result_streak",
        default=0)
    watermark["no_result_streak"] = 0
    _transition(artifact, "path_switch", note=trigger_reason)
    recovered_revision = _increment_goal_revision(
        artifact, artifact_path=str(path))
    path_state["last_recovery_revision"] = recovered_revision
    if "intent_sha256" in artifact:
        artifact["checkpoint_materialized"] = False

    def build_target_switch_response():
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        _, view_ps = view
        return {
            "goal_id": goal,
            "state": goal_field_str(artifact, "state", "state", default=""),
            "revision": _goal_revision_value(
                artifact, artifact_path=str(path)),
            "current_path_id": path_id,
            "path_state": view_ps,
            "progress_summary": _progress_summary(
                artifact, artifact_path=str(path), view=view),
            "path_budget": _path_budget_summary(
                artifact, artifact_path=str(path), view=view),
            "progress_watermark": _goal_watermark(
                artifact, default=None),
        }

    return _commit_goal_artifact(
        path, artifact, build_target_switch_response, original=original)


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
            working, original, err = _begin_goal_mutation(path, goal, None)
            if err is not None:
                return err
            artifact = working
            path_state = _as_path_state(artifact)
            handoff = goal_field_nullable(
                path_state, "handoff", "path_state.handoff",
                kind="dict", default=None)
            if goal_field_str(artifact, "state", "state", default="") != "PARKED" \
                    or handoff is None:
                return _error(CODE_SCHEMA_VIOLATION,
                              "handoff notes apply only to a PARKED goal with a handoff")
            handoff["needs_user_decision"] = {
                "category": category, "why_user": why_user,
                "question": question,
            }
            _append_history(artifact, "handoff_note",
                            note="{0}: {1}".format(category, question))

            def build_handoff_response():
                view = _goal_path_artifact_view(
                    artifact, artifact_path=str(path))
                return {
                    "goal_id": goal,
                    "state": goal_field_str(artifact, "state", "state", default=""),
                    "handoff": handoff,
                    "progress_summary": _progress_summary(
                        artifact, artifact_path=str(path), view=view),
                }

            return _commit_goal_artifact(
                path, artifact, build_handoff_response, original=original)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _validate_adapter_round_limit_edit(record):
    """Validate the complete adapter round-limit edit payload once, before
    any native business save (M10-03 / DEC-665)."""
    if not isinstance(record, dict) or record.keys() != {
            "old_max_rounds", "new_max_rounds", "rounds_started", "reason"}:
        raise ValueError("invalid adapter round-limit edit record")
    if record.get("reason") != "resume_after_rounds_exhausted":
        raise ValueError("invalid adapter round-limit edit record")
    for field in ("old_max_rounds", "new_max_rounds", "rounds_started"):
        value = record.get(field)
        if type(value) is not int or value < 0:
            raise ValueError("invalid adapter round-limit edit record")
    if (record["old_max_rounds"] <= 0
            or record["new_max_rounds"] <= record["old_max_rounds"]):
        raise ValueError("invalid adapter round-limit edit record")
    return record


def record_advance_round_limit_edit(artifact, record):
    """Append an adapter round-limit edit to the current path (idempotent)."""
    record = _validate_adapter_round_limit_edit(record)
    path_state = _as_path_state(artifact)
    path = _current_path(path_state)
    extensions = goal_field_list(
        path, "round_limit_extensions", "path_state.paths[].round_limit_extensions",
        default=[])
    for existing in extensions:
        goal_field_checked(
            existing, "path_state.paths[].round_limit_extensions[]", "dict")
        same = True
        for key in ("old_max_rounds", "new_max_rounds", "rounds_started"):
            existing_value = goal_field_nullable(
                existing, key,
                "path_state.paths[].round_limit_extensions[][{0!r}]".format(key),
                kind="int", default=None)
            if existing_value != record.get(key):
                same = False
                break
        if same and goal_field_optional_str(
                existing, "reason",
                "path_state.paths[].round_limit_extensions[][ 'reason']")                 != record.get("reason"):
            same = False
        if same:
            return False
    entry = {
        "at": _now_iso(),
        "path_id": goal_field_optional_str(
            path, "path_id", "path_state.paths[].path_id"),
        **record,
        "artifact_revision": _goal_revision_value(artifact),
    }
    extensions.append(entry)
    path["round_limit_extensions"] = extensions
    state_extensions = goal_field_list(
        path_state, "round_limit_extensions",
        "path_state.round_limit_extensions", default=[])
    state_extensions.append(entry)
    path_state["round_limit_extensions"] = state_extensions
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
    shape_error = _goal_artifact_shape_error(artifact, str(path))
    if shape_error is not None:
        return shape_error
    try:
        view = _goal_path_artifact_view(artifact, artifact_path=str(path))
        line_faces = _read_only_line_reconcile(
            artifact, governance_dir, artifact_path=str(path), view=view)
        judgment = goal_path_switch_judgment(
            artifact, governance_dir=governance_dir,
            reconcile_details=line_faces.get("details"),
            artifact_path=str(path), view=view)
        return _status_from_artifact(
            artifact, line_faces=line_faces, judgment=judgment,
            artifact_path=str(path), view=view)
    except GoalFieldError as exc:
        return _error(CODE_SCHEMA_VIOLATION, str(exc))


def _line_keys_with_state(path_state, *, artifact_path=None) -> list:
    """Every line the artifact carries a record or marker for."""
    keys = set()
    for name in ("line_pending", "line_parked", "line_paths",
                 "line_path_history", "line_switch_index"):
        if name == "line_pending":
            value = _goal_path_line_pending(
                path_state, artifact_path=artifact_path)
        else:
            value = goal_field_dict(
                path_state, name, "path_state." + name,
                artifact_path=artifact_path, default={})
        keys.update(str(key) for key in value)
    return sorted(key for key in keys if _LINE_KEY_RE.fullmatch(key)
                  and all(_line_key_parts(key)))


def _read_only_line_reconcile(artifact, governance_dir, *,
                              artifact_path=None, view=None) -> dict:
    """K1R 必改 1 — status's read-only shape recomputation (design §1.2 step 7).

    Each line with a line-level record or marker is compared against the
    review ledger WITHOUT writing anything.  Inconsistent markers are
    disclosed as ``LINE_MARKER_STALE:<line_key>``; a ledger/target the
    status cannot verify is ``LINE_MARKER_UNVERIFIED:<line_key>``.

    K1R 备注 1-3 (K5/A2):
    - the comparison runs for RUNNING goals only — the hook writes markers
      for RUNNING goals only, so any other state would always look stale;
    - when several goals share the task, the hook writes only the
      max-revision artifact: a different goal is disclosed as
      ``LINE_MARKER_MULTI_GOAL:<hook_goal_id>`` instead of stale;
    - the review ledger is read ONCE and reused by every line and by the
      coverage count (``rows=``);
    - every line's read-only reconcile facts (expected round, trigger id,
      marker round) ride under ``line_review.reconcile`` so a refused
      registration can be retried from the disclosure.
    """
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    view, path_state = view
    artifact_lines = _line_keys_with_state(
        path_state, artifact_path=artifact_path)
    data = _review_event_rows(governance_dir)
    task_ref = goal_field_str(
        artifact, "task_ref", "task_ref", artifact_path=artifact_path,
        default="")
    coverage = line_review_coverage(
        governance_dir, task_ref, rows=data)
    ledger_lines = (list(coverage.get("lines") or [])
                    if coverage.get("available") else [])
    lines = sorted(set(artifact_lines) | set(ledger_lines))
    multiple = None
    artifact_state = goal_field_str(
        artifact, "state", "state", artifact_path=artifact_path, default="")
    artifact_goal_id = goal_field_str(
        artifact, "goal_id", "goal_id", artifact_path=artifact_path,
        default="")
    compare = artifact_state == "RUNNING"
    if compare:
        try:
            scan = _scan_task_artifacts(governance_dir, task_ref)
            matches = _running_task_artifacts(scan)
        except (OSError, ValueError):
            matches = []
        if matches:
            hook_path, _picked = _pick_task_artifact(matches)
            hook_goal = str(hook_path.stem)
            if len(matches) > 1:
                multiple = {"hook_goal_id": hook_goal,
                            "artifacts": [str(item[0]) for item in matches]}
                compare = hook_goal == artifact_goal_id
    stale = []
    unverified = []
    details = {}
    for line_key in lines:
        reconciled = reconcile_line_markers(
            view, line_key, governance_dir=governance_dir, write=False,
            rows=data)
        pending_map = _goal_path_line_pending(
            path_state, artifact_path=artifact_path)
        pending = (goal_field_dict(
            pending_map, line_key,
            "path_state.line_pending[{0!r}]".format(line_key),
            artifact_path=artifact_path) if line_key in pending_map else {})
        pending_review = None
        pending_id = None
        pending_field_error = ""
        try:
            pending_review = goal_field_optional_str(
                pending, "trigger_review",
                "path_state.line_pending[{0!r}].trigger_review".format(
                    line_key), artifact_path=artifact_path)
            pending_id = goal_field_optional_str(
                pending, "trigger_id",
                "path_state.line_pending[{0!r}].trigger_id".format(line_key),
                artifact_path=artifact_path)
        except GoalFieldError as exc:
            pending_field_error = str(exc)
        detail = {
            "result": (reconciled.get("result") if reconciled.get("ok")
                       else "no_conclusion"),
            "trigger_review": (reconciled.get("trigger_review")
                               if reconciled.get("ok") else None),
            "trigger_id": None,
            "marker_trigger_review": pending_review,
            "marker_trigger_id": pending_id,
            "accepted_round": (reconciled.get("accepted_round")
                               if reconciled.get("ok") else None),
            "window": (reconciled.get("window")
                       if reconciled.get("ok") else None),
        }
        if reconciled.get("field_error"):
            detail["marker_field_error"] = reconciled.get("field_error")
        if pending_field_error:
            detail["marker_field_error"] = pending_field_error
        if not reconciled.get("ok"):
            detail["detail"] = reconciled.get("detail")
            unverified.append(line_key)
            details[line_key] = detail
            continue
        if (detail["result"] == "pending"
                and detail["marker_trigger_review"] == detail["trigger_review"]):
            # The marker already names the expected round: a re-registration
            # can use its token as-is.
            detail["trigger_id"] = detail["marker_trigger_id"]
        details[line_key] = detail
        parked_map = goal_field_dict(
            path_state, "line_parked", "path_state.line_parked",
            artifact_path=artifact_path, default={})
        if line_key in parked_map:
            # Parking is the line's terminal marker until new information;
            # the reconciler itself never clears or refreshes it.
            detail["parked"] = True
            continue
        if not compare:
            continue
        marker_round = _review_round_number(detail["marker_trigger_review"])
        result = detail["result"]
        if result == "pending":
            if not pending or pending_review != reconciled.get(
                    "trigger_review"):
                stale.append(line_key)
        elif result == "accepted":
            accepted_round = detail["accepted_round"]
            line_paths_map = goal_field_dict(
                path_state, "line_paths", "path_state.line_paths",
                artifact_path=artifact_path, default={})
            if goal_field_list(
                    line_paths_map, line_key,
                    "path_state.line_paths[{0!r}]".format(line_key),
                    artifact_path=artifact_path, default=[]):
                stale.append(line_key)
            elif pending and (
                    marker_round is None
                    or (type(accepted_round) is int
                        and marker_round < accepted_round)):
                stale.append(line_key)
        elif result == "no_limit" and pending:
            stale.append(line_key)
    return {"lines": lines, "stale": stale, "unverified": unverified,
            "coverage": coverage, "details": details,
            "multiple_goals": multiple}


def _status_from_artifact(artifact, line_faces=None, judgment=None, *,
                          artifact_path=None, view=None) -> dict:
    """Project a loaded or just-persisted goal artifact without rereading it."""
    if view is None:
        view = _goal_path_artifact_view(
            artifact, artifact_path=artifact_path)
    if not isinstance(judgment, dict):
        judgment = goal_path_switch_judgment(
            artifact, artifact_path=artifact_path, view=view)
    line_review = _line_review_summary(
        artifact, artifact_path=artifact_path, view=view)
    disclosures = _source_disclosures(artifact)
    line_faces = line_faces if isinstance(line_faces, dict) else {}
    coverage = line_faces.get("coverage")
    if isinstance(coverage, dict):
        line_review["coverage"] = coverage
        if not coverage.get("available"):
            if "LINE_ROUNDS_UNVERIFIED" not in disclosures:
                disclosures.append("LINE_ROUNDS_UNVERIFIED")
        elif int(coverage.get("unattributed_rounds", 0) or 0) > 0:
            marker = "LINE_ROUNDS_UNATTRIBUTED:{0}".format(
                coverage["unattributed_rounds"])
            if marker not in disclosures:
                disclosures.append(marker)
    for line_key in line_faces.get("stale") or []:
        marker = "LINE_MARKER_STALE:{0}".format(line_key)
        if marker not in disclosures:
            disclosures.append(marker)
    for line_key in line_faces.get("unverified") or []:
        marker = "LINE_MARKER_UNVERIFIED:{0}".format(line_key)
        if marker not in disclosures:
            disclosures.append(marker)
    multiple = line_faces.get("multiple_goals")
    if isinstance(multiple, dict) and multiple.get("hook_goal_id"):
        marker = "LINE_MARKER_MULTI_GOAL:{0}".format(multiple["hook_goal_id"])
        if marker not in disclosures:
            disclosures.append(marker)
    # K1R 备注 3 (K5/A2): the read-only reconcile facts and rounds ride
    # under line_review — a coordinator refused for a stale token can
    # retry from the disclosure instead of guessing.
    line_review["reconcile"] = {
        "lines": line_faces.get("details") or {},
        "multiple_goals": multiple,
    }
    line_review["stale"] = list(line_faces.get("stale") or [])
    for line_key in line_review["line_pending"]:
        marker = "LINE_PENDING:{0}".format(line_key)
        if marker not in disclosures:
            disclosures.append(marker)
    for line_key in line_review["line_parked"]:
        marker = "LINE_PARKED:{0}".format(line_key)
        if marker not in disclosures:
            disclosures.append(marker)
    artifact_goal_id = goal_field_str(
        artifact, "goal_id", "goal_id", artifact_path=artifact_path,
        default="")
    artifact_state = goal_field_str(
        artifact, "state", "state", artifact_path=artifact_path, default="")
    artifact_revision = _goal_revision_value(
        artifact, artifact_path=artifact_path)
    artifact_rules = goal_field_str(
        artifact, "rules_version", "rules_version",
        artifact_path=artifact_path, default="")
    artifact_task_ref = goal_field_str(
        artifact, "task_ref", "task_ref", artifact_path=artifact_path,
        default="")
    artifact_zones = goal_field_dict(
        artifact, "budget_consumption", "budget_consumption",
        artifact_path=artifact_path, default={})
    artifact_scope = goal_field_nullable(
        artifact, "scope_ruling", "scope_ruling", kind="dict",
        artifact_path=artifact_path, default=None)
    artifact_unauthorized = goal_field_list(
        artifact, "unauthorized_attempts", "unauthorized_attempts",
        artifact_path=artifact_path, default=[])
    _, status_path_state = view
    result = {
        "goal_id": artifact_goal_id,
        "state": artifact_state,
        "revision": artifact_revision,
        "artifact_revision": artifact_revision,
        "rules_version": artifact_rules,
        "task_ref": artifact_task_ref,
        "zones": artifact_zones,
        "scope_ruling": artifact_scope,
        "open_unauthorized_attempts": len(artifact_unauthorized),
        "generated_at": _now_iso(),
        "path_state": status_path_state,
        "path_budget": _path_budget_summary(
            artifact, artifact_path=artifact_path, view=view),
        "progress_summary": _progress_summary(
            artifact, artifact_path=artifact_path, view=view),
        "line_review": line_review,
        "path_switch": judgment,
        "current_path_id": goal_field_optional_str(
            status_path_state, "current_path_id", "path_state.current_path_id",
            artifact_path=artifact_path),
        "disclosures": disclosures,
    }
    if artifact_state in ("DRAINING", "CHECKPOINTED"):
        result["legacy_recovery_token"] = _legacy_recovery_token(artifact)
    if "intent_sha256" in artifact:
        try:
            used = _bound_usage(artifact)
            effective = _effective_budget_config(artifact)
            zones = _judge_bound_usage(used, effective)["zones"]
        except ValueError as exc:
            return _error(CODE_SCHEMA_VIOLATION, str(exc))
        bound_config = goal_field_dict(
            artifact, "budget_config", "budget_config",
            artifact_path=artifact_path, default={})
        unmeasured = sorted(bound_config.keys() - used.keys())
        signals = {zone["zone"] for zone in zones.values()}
        signal = "unknown" if unmeasured else "safe"
        for candidate in ("warning", "danger"):
            if candidate in signals:
                signal = candidate
        artifact_obligations = goal_field_list(
            artifact, "obligations", "obligations",
            artifact_path=artifact_path, default=[])
        artifact_checkpoint = goal_field_bool(
            artifact, "checkpoint_materialized", "checkpoint_materialized",
            artifact_path=artifact_path, default=False)
        usage_source_map = goal_field_dict(
            artifact, "usage_source", "usage_source",
            artifact_path=artifact_path, default={})
        result.update({
            key: goal_field_str(
                artifact, key, key, artifact_path=artifact_path,
                default="")
            for key in _INTENT_FIELDS},
                      obligations=artifact_obligations, zones=zones,
                      checkpoint_materialized=artifact_checkpoint,
                      budget_signal=signal, unmeasured_dimensions=unmeasured,
                      usage_source={
                          dimension: usage_source_map.get(dimension, "unknown")
                          for dimension in bound_config})
        if "native_dsh" in artifact:
            result["native_dsh"] = artifact["native_dsh"]
        if "tree_stop" in artifact:
            result["tree_stop"] = goal_field_nullable(
                artifact, "tree_stop", "tree_stop", kind="dict",
                artifact_path=artifact_path, default=None)
        if "direct_work" in artifact:
            result["execution_packet"] = {
                "goal_id": goal_field_str(
                    artifact, "goal_id", "goal_id",
                    artifact_path=artifact_path, default=""),
                "contract_sha256": goal_field_str(
                    artifact, "contract_sha256", "contract_sha256",
                    artifact_path=artifact_path, default=""),
                **goal_field_dict(
                    artifact, "direct_work", "direct_work",
                    artifact_path=artifact_path, default={})}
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
    lines.append("path_attempt={0}".format(goal_field_int(
        current, "work_rounds", "progress_summary.paths[].work_rounds",
        default=0)))
    lines.append("accepted={0}".format(goal_field_int(
        current, "accepted_results",
        "progress_summary.paths[].accepted_results", default=0)))
    lines.append("refusals={0}".format(summary.get("refusals", 0)))
    lines.append("parked={0}".format(str(bool(summary.get("parked"))).lower()))
    handoff = summary.get("handoff") or {}
    lines.append("handoff={0}".format(handoff.get("handoff_id", "")))
    lines.append("round_limit_extensions={0}".format(
        len(summary.get("round_limit_extensions") or [])))
    line_review = status.get("line_review") or {}
    for line_key in sorted(line_review.get("line_pending") or {}):
        lines.append("line_pending={0}".format(line_key))
    for line_key in sorted(line_review.get("line_parked") or {}):
        lines.append("line_parked={0}".format(line_key))
    # FIX-717 4.3 / A5 / M1-01: format the ONE goal-artifact applicability
    # judgment; this renderer never guesses registration eligibility.
    from governance_readers import (render_goal_path_switch_command,
                                    render_goal_whole_path_switch_command,
                                    render_goal_parked_guidance)
    goal_id = str(status.get("goal_id") or "")
    state = str(status.get("state") or "")
    reconcile = line_review.get("reconcile") or {}
    details = reconcile.get("lines") or {}
    judgment = status.get("path_switch")
    if not isinstance(judgment, dict):
        ps = status.get("path_state")
        if not isinstance(ps, dict):
            ps = {
                "switch_pending": bool(summary.get("switch_pending")),
                "pending_switch": (
                    {"trigger_id": summary.get("pending_trigger_id")}
                    if summary.get("switch_pending") else None),
                "parked": bool(summary.get("parked")),
                "handoff": summary.get("handoff") or {},
                "line_pending": line_review.get("line_pending") or {},
                "line_parked": line_review.get("line_parked") or {},
            }
        artifact_view = {
            "goal_id": goal_id, "state": state,
            "revision": status.get("revision"),
            "task_ref": status.get("task_ref") or "",
            "path_state": ps,
            "tree_stop": status.get("tree_stop") or {},
        }
        judgment = goal_path_switch_judgment(
            artifact_view, reconcile_details=details)
    tree_pending = bool(judgment.get("tree_stop_pending"))
    if tree_pending:
        lines.append("tree_stop=PENDING")
    whole = judgment.get("whole") or {}
    if (whole.get("command_kind") == "whole_path_switch"
            and whole.get("trigger_id")):
        if whole.get("requires_new_info"):
            label = ("legacy DRAINING/CHECKPOINTED recovery"
                     if whole.get("mode") == "legacy_recovery"
                     else "whole goal PARKED")
            lines.append(
                "path_switch_guidance={0}: add a new DEC-<n> or EVD-<n> in "
                "--stagnation-evidence before running the command".format(
                    label))
        lines.append("path_switch_command="
                     + render_goal_whole_path_switch_command(
                         goal_id, whole["trigger_id"]))
    elif (tree_pending or whole.get("mode") != "none"
          or whole.get("verify_reason")):
        lines.append(
            "path_switch_verify=goal-bridge --action status --goal {0}"
            .format(goal_id))
    if status.get("legacy_recovery_token"):
        lines.append("legacy_recovery_token={0}".format(
            status.get("legacy_recovery_token")))
    line_faces = judgment.get("lines") or {}
    for line_key in sorted(line_faces):
        line_face = line_faces.get(line_key) or {}
        if line_face.get("parked"):
            if line_face.get("command_kind") == "goal_line_parked":
                guidance = render_goal_parked_guidance(
                    goal_id=goal_id, line_key=line_key,
                    trigger_id=line_face.get("trigger_id"),
                    trigger_review=line_face.get("trigger_review") or "",
                    goal_state=state, tree_stop_pending=tree_pending,
                    judgment=line_face)
                if guidance.get("command"):
                    lines.append(
                        "line_parked_guidance=add a new DEC-<n> or EVD-<n> in "
                        "--stagnation-evidence before running the command")
                    lines.append("line_parked_command={0}={1}".format(
                        line_key, guidance["command"]))
                    continue
            lines.append(
                "line_parked_verify=goal-bridge --action status --goal {0}"
                .format(goal_id))
        elif line_face.get("command_kind") == "goal_line_pending":
            lines.append("line_pending_command={0}={1}".format(
                line_key, render_goal_path_switch_command(
                    goal_id, line_key, line_face.get("trigger_review"),
                    line_face.get("trigger_id"))))
        else:
            lines.append(
                "line_pending_verify=goal-bridge --action status --goal {0}"
                .format(goal_id))
    # K5S N-11 (K-06): the coordinator reads the text face — an unattributed
    # round must carry its reason here too, not only the count in the
    # disclosure (the JSON face already has ``unattributed_reasons``).
    coverage = line_review.get("coverage") or {}
    for reason in coverage.get("unattributed_reasons") or []:
        lines.append("unattributed_reason={0}".format(reason))
    # K1R 备注 13 (K5/A2): the text face carries the JSON face's line
    # disclosures (the coordinator reads the text face; the round data is
    # what makes a refused registration retryable in one step).
    reconcile = line_review.get("reconcile") or {}
    detail_lines = reconcile.get("lines") or {}
    for line_key in line_review.get("stale") or []:
        detail = detail_lines.get(line_key) or {}
        lines.append("line_stale={0} expected={1} marker={2}".format(
            line_key, detail.get("trigger_review") or "-",
            detail.get("marker_trigger_review") or "-"))
    for disclosure in status.get("disclosures") or []:
        if str(disclosure).startswith((
                "LINE_MARKER_STALE:", "LINE_MARKER_UNVERIFIED:",
                "LINE_MARKER_MULTI_GOAL:", "LINE_ROUNDS_UNATTRIBUTED:",
                "LINE_ROUNDS_UNVERIFIED")):
            lines.append("disclosure={0}".format(disclosure))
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
    parser.add_argument("--gate", default="",
                        help="review gate for --action record: with --task "
                             "it forms the line key <task>:<gate> so a "
                             "parked line refuses only its own records")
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
                        help="the user decision authorizing the "
                             "ruling/resume: DEC-<n> from the decision "
                             "ledger (authorized_by must be an existing "
                             "user decision DEC-<n> naming this goal)")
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
                        help="stagnation evidence containing trigger_id=<id>; "
                             "a line-level path-switch (--line-key) also "
                             "requires trigger_review=<marker review round>")
    parser.add_argument("--unresolved-findings", dest="unresolved_findings",
                        default="",
                        help="unresolved findings carried into the new "
                             "approach's first review round (required for "
                             "--action path-switch)")
    parser.add_argument("--line-key", dest="line_key", default="",
                        help="review line <task>:<gate> for a line-level "
                             "path-switch (review limit)")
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
            if "contract_sha256" not in artifact or goal_field_str(
                    artifact, "state", "state", default="") != "RUNNING" \
                    or goal_field_list(
                        artifact, "obligations", "obligations", default=[]):
                raise ValueError("goal is unbound, paused, or has open obligations")
            if has_active_goal_work(
                    Path(governance_dir), goal,
                    goal_field_str(artifact, "task_ref", "task_ref", default="")):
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
                      "line_park_after_switches": LINE_PARK_AFTER_SWITCHES,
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
        gate = str(getattr(args, "gate", "") or "").strip()
        task_ref = str(getattr(args, "task", "") or "").strip()
        line_key = None
        if gate:
            # FIX-690 §3.1 (N-16): the line key is computed from task+gate;
            # a gate without a task cannot name a line.
            if not task_ref:
                return _emit(_error(
                    CODE_SCHEMA_VIOLATION,
                    "--gate requires --task: the record line is "
                    "<task>:<gate>"))
            if not _LINE_KEY_RE.fullmatch(line_key_for(task_ref, gate)):
                return _emit(_error(
                    CODE_SCHEMA_VIOLATION,
                    "--gate must match [A-Za-z0-9][A-Za-z0-9._-]* "
                    "(got {0!r})".format(gate)))
            line_key = line_key_for(task_ref, gate)
        return _emit(record_execution(
            goal, rounds=getattr(args, "rounds", None),
            tokens=getattr(args, "tokens", None),
            seconds=getattr(args, "seconds", None),
            cost=getattr(args, "cost", None),
            in_flight=bool(getattr(args, "in_flight", False)),
            task_ref=task_ref, line_key=line_key,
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
            unresolved_findings=getattr(args, "unresolved_findings", ""),
            line_key=getattr(args, "line_key", "") or None,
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
