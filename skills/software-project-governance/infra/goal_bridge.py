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
    "LINE_PARK_AFTER_SWITCHES",
    "PATH_PARK_AFTER_EMPTY_PATHS",
    "PATH_STAGNATION_ROUNDS",
    "STATES",
    "STATE_TRANSITIONS",
    "SWITCH_MENU",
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
    "task_line_parked_row",
    "task_line_state",
    "validate_path_record_fields",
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

#: FIX-690 §3.8: the task-level (no goal artifact) line's EVD row types.
#: K1's parked-line guard reads the SECOND literal — the type cell of the
#: parking row — so the writer must keep it exact.
TASK_LINE_PATH_TYPE = "换路径"
TASK_LINE_PARKED_TYPE = "换路径-停放"

#: FIX-690 §3.8: the machine marker segment every path record carries
#: (evidence rows put it in the 事实依据 cell BEFORE the writer's own
#: trailing machine marker; the rendered text is one physical line — the
#: row validator refuses breaks).
PATH_SWITCH_MARKER_PREFIX = "path-switch evidence: "

#: FIX-690 §2.1: a line key is ``<task>:<gate>`` (the review line identity).
_LINE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9][A-Za-z0-9._-]*$")
_DEC_ID_RE = re.compile(r"^DEC-\d+$")
_EVD_ID_RE = re.compile(r"\bEVD-\d+\b")
_TECH_DEC_ID_RE = re.compile(r"\bDEC-\d+\b")
_REVIEW_ROUND_RE = re.compile(r"^REVIEW-[A-Za-z0-9._-]+-R(\d+)(?:-[A-Za-z0-9-]+)?$")
_UNRESOLVED_DISCLOSURE_LIMIT = 200
_PATH_TRIGGER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_PATH_SWITCH_MARKER_RE = re.compile(
    re.escape(PATH_SWITCH_MARKER_PREFIX)
    + r"trigger_id=(?P<trigger_id>[A-Za-z0-9._:-]+); "
      r"trigger_review=(?P<trigger_review>REVIEW-[A-Za-z0-9._-]+-R\d+"
      r"(?:-[A-Za-z0-9-]+)?); "
      r"switch_type=(?P<switch_type>[A-Za-z0-9._-]+); "
      r"line=(?P<line>record_only|goal=[A-Za-z0-9._-]+); "
      r"unresolved_findings=(?P<unresolved_findings>.+?)(?:\s*（机器写入：|$)")

#: Mirror of ``checks.review_fuse.FUSE_FALLBACK_LIMIT`` for the case where
#: that module cannot even be imported (K1R 备注 6): status and the line
#: registration must not crash on a packaging problem. The value is the
#: same conservative M the registry fallback uses.
_SEGMENT_LIMIT_MIRROR = 3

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
        line_history = path_state.get("line_path_history")
        if isinstance(line_history, dict):
            for line_key, records in list(line_history.items()):
                if isinstance(records, list):
                    line_history[line_key] = records[-_MAX_HISTORY:]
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
                     trigger_reason=None, trigger_id=None,
                     unresolved_findings="") -> dict:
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
        "line_paths": {},
        "line_path_history": {},
        "line_pending": {},
        "line_parked": {},
        "line_switch_index": {},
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
        "line_review": _line_review_summary(artifact),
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


def _line_switch_used_types(path_state, line_key) -> list:
    used = []
    for record in (path_state.get("line_paths") or {}).get(line_key) or []:
        if isinstance(record, dict) and record.get("switch_type"):
            used.append(record["switch_type"])
    return used


def _line_path_brief(record) -> dict:
    keys = ("path_id", "switch_type", "idea", "unresolved_findings",
            "trigger_review", "trigger_id", "recorded_at")
    return {key: record.get(key) for key in keys}


def _last_line_unresolved(path_state, line_key) -> str:
    records = (path_state.get("line_paths") or {}).get(line_key) or []
    for record in reversed(records):
        if isinstance(record, dict) and record.get("unresolved_findings"):
            return str(record["unresolved_findings"])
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
    actually needs the ``observed_loop`` mapping.
    """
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


def _latest_line_trigger_round(line_paths) -> int | None:
    latest = None
    for record in line_paths or []:
        if not isinstance(record, dict):
            continue
        parsed = _review_round_number(record.get("trigger_review"))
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
    line_paths = list((path_state.get("line_paths") or {}).get(line_key) or [])
    window = review_path_window(
        task_id, gate, governance_dir=governance_dir, line_paths=line_paths,
        max_rounds=max_rounds, rows=rows)
    if not window.get("ok"):
        return {"ok": False, "result": "no_conclusion",
                "detail": window.get("detail", "")}
    accepted = window.get("accepted_round") is not None
    latest = window.get("latest_limit")
    pending = path_state.setdefault("line_pending", {})
    index = path_state.setdefault("line_switch_index", {})
    archived = False
    refreshed = False
    if write:
        # (a) A pass after the last line path record archives that segment.
        # Only a non-empty segment is archived — a re-run after the archive
        # must not clear the pass-window's pending marker again.  With an
        # empty segment, a pass that is NEWER than the pending marker still
        # invalidates it (the marker predates the pass).
        if line_paths and accepted:
            history = path_state.setdefault("line_path_history", {}).setdefault(
                line_key, [])
            history.extend(line_paths)
            path_state["line_paths"][line_key] = []
            index[line_key] = 0
            archived = True
            pending.pop(line_key, None)
        elif accepted:
            entry = pending.get(line_key)
            entry_round = (_review_round_number(entry.get("trigger_review"))
                           if isinstance(entry, dict) else None)
            if entry_round is not None \
                    and entry_round < window["accepted_round"]:
                pending.pop(line_key, None)
                index[line_key] = 0
        if latest is not None and line_key not in (path_state.get("line_parked") or {}):
            entry = pending.get(line_key)
            if not isinstance(entry, dict):
                entry = {"trigger_id": os.urandom(6).hex()}
                pending[line_key] = entry
            if entry.get("trigger_review") != latest["review_id"]:
                if entry.get("trigger_review"):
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
    return {
        "ok": True,
        "result": "pending" if latest is not None else (
            "accepted" if accepted else "no_limit"),
        "archived": archived,
        "refreshed": refreshed,
        "trigger_review": latest["review_id"] if latest is not None else None,
        "trigger_id": entry.get("trigger_id"),
        "accepted_round": window.get("accepted_round"),
        "window": {"start": window.get("window_start"), "nc": window.get("nc"),
                   "limit": window.get("limit")},
    }


def _line_switch_accepted(artifact, line_key, *, governance_dir) -> dict:
    """FIX-690 §1.2 step 4/§3.1 — a pass only re-runs the reconciler."""
    return reconcile_line_markers(artifact, line_key,
                                  governance_dir=governance_dir, write=True)


def _goal_state_dir(governance_dir, state_dir=None) -> Path:
    return (Path(state_dir) if state_dir is not None
            else Path(governance_dir) / STATE_DIR_NAME)


def _scan_task_artifacts(task_id, governance_dir, state_dir=None):
    """Goal artifacts bound to ``task_ref == task_id`` (raw scan)."""
    base = _goal_state_dir(governance_dir, state_dir)
    matches = []
    unreadable = []
    if not base.is_dir():
        return matches, unreadable
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            unreadable.append({"path": str(path), "error": str(exc)})
            continue
        if not isinstance(data, dict):
            unreadable.append({"path": str(path), "error": "not a JSON object"})
            continue
        if str(data.get("task_ref") or "") != str(task_id):
            continue
        path_state = data.get("path_state")
        if not isinstance(path_state, dict):
            path_state = {}
        if data.get("state") != "RUNNING" or path_state.get("parked"):
            continue
        matches.append((path, data))
    return matches, unreadable


def _pick_task_artifact(matches):
    """Most recently revised artifact wins; ties break on the file name."""
    return max(matches, key=lambda item: (int(item[1].get("revision") or 0),
                                          str(item[0])))


def line_path_records(task_id, gate, *, governance_dir,
                      state_dir=None) -> list:
    """Best-effort current line path records for the trigger judgment."""
    try:
        matches, _unreadable = _scan_task_artifacts(
            task_id, governance_dir, state_dir)
        if not matches:
            return []
        _path, data = _pick_task_artifact(matches)
        path_state = data.get("path_state")
        if not isinstance(path_state, dict):
            return []
        records = (path_state.get("line_paths") or {}).get(
            line_key_for(task_id, gate))
        return list(records) if isinstance(records, list) else []
    except (OSError, ValueError):
        return []


def task_line_rows(governance_dir, task_id):
    """FIX-690 §3.8 — the task-level line's EVD rows, archives included.

    Returns ``(rows, error)``: the ``换路径``/``换路径-停放`` rows whose
    TASK cell equals ``task_id`` WHOLE (N-8), in APPEND order — the archive
    volumes (older, in replay order) first, then the hot working set — each
    ``{"evd_id", "type", "date", "text", "cells", "marker"}`` (``marker``
    is the parsed machine segment or None — a direct-write row without it
    is read but never counted).  ``error`` is the read-failure text when the
    hot ledger or an archive volume cannot be read; callers fail closed on
    it.  The archive volumes are read through the existing evidence source
    (the K1 guard's hot-only read lost a parking row after archival).
    """
    from governance_archive_data import GovernanceDataSource

    try:
        rows = GovernanceDataSource(Path(governance_dir)).get_all_family_rows(
            "EVD")
    except (OSError, ValueError, UnicodeError) as exc:
        return [], "evidence ledger unreadable: {0}".format(exc)
    wanted = str(task_id or "")
    ordered = ([item for item in rows if item.get("source") == "cold"]
               + [item for item in rows if item.get("source") != "cold"])
    selected = []
    for item in ordered:
        line = item.get("line") or ""
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[1] != wanted:
            continue
        if cells[2] not in (TASK_LINE_PATH_TYPE, TASK_LINE_PARKED_TYPE):
            continue
        selected.append({
            "evd_id": cells[0],
            "type": cells[2],
            "date": cells[7] if len(cells) > 7 else "",
            "text": line.strip(),
            "cells": cells,
            "marker": parse_path_switch_marker(line),
        })
    return selected, None


def task_line_parked_row(governance_dir, task_id):
    """The task-level line's parked row id, or ``None`` (archives covered).

    Raises ``ValueError`` when the evidence ledger cannot be read — the
    guard converts that to its fail-closed unreadable refusal (K1's
    contract); the raised text is the read failure, not a refusal payload.
    """
    rows, error = task_line_rows(governance_dir, task_id)
    if error:
        raise ValueError(error)
    parked = None
    for row in rows:
        if row["type"] == TASK_LINE_PARKED_TYPE:
            parked = row["evd_id"]
        else:
            parked = None
    return parked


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


def task_line_state(governance_dir, task_id):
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
    rows, error = task_line_rows(governance_dir, task_id)
    if error:
        return {"ok": False, "reason": error}
    passes = task_review_pass_dates(governance_dir, task_id)
    if not passes["ok"]:
        return {"ok": False, "reason": passes["reason"]}
    last_pass = passes["dates"][-1] if passes["dates"] else ""
    # Only ``line=record_only`` rows carrying the machine marker are the
    # task-level line's records; a goal-backed row or a direct-write row
    # without the marker is readable but never counted (design §3.8/5.3 #9).
    window = [row for row in rows
              if row["type"] == TASK_LINE_PATH_TYPE
              and row.get("marker")
              and row["marker"].get("line") == "record_only"
              and (not last_pass or row["date"] > last_pass)]
    parked_row = None
    for row in rows:
        if row["type"] == TASK_LINE_PARKED_TYPE:
            parked_row = row["evd_id"]
        else:
            parked_row = None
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
        matches, unreadable = _scan_task_artifacts(
            task_id, governance_dir, state_dir)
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
                artifact, err = _load_artifact(path, goal, None)
                if err is not None:
                    return {"result": "disclosed",
                            "error": str(err.get("detail") or err)}
                outcome = _line_switch_accepted(
                    artifact, line_key, governance_dir=governance_dir)
                if outcome.get("ok"):
                    _save(path, artifact)
                result = {**outcome, "goal_id": goal,
                          "state": artifact["state"]}
                if len(matches) > 1:
                    result["multiple_goals"] = [str(item[0])
                                                for item in matches]
                    result["disclosed"] = True
                return result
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
        matches, unreadable = _scan_task_artifacts(
            task_id, governance_dir, state_dir)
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
                artifact, err = _load_artifact(path, goal, None)
                if err is not None:
                    return {"result": "disclosed",
                            "error": str(err.get("detail") or err)}
                outcome = _review_limit_trigger(
                    artifact, line_key, trigger_review=trigger_review,
                    trigger_source=LINE_TRIGGER_SOURCE,
                    governance_dir=governance_dir,
                    unresolved_findings_ref=unresolved_findings_ref)
                if outcome.get("result") in (
                        "pending", "already_pending", "parked"):
                    _save(path, artifact)
                result = {**outcome, "goal_id": goal,
                          "state": artifact["state"]}
                if len(matches) > 1:
                    result["multiple_goals"] = [str(item[0])
                                                for item in matches]
                    result["disclosed"] = True
                if unreadable:
                    result["unreadable_artifacts"] = unreadable
                    result["disclosed"] = True
                return result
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
    pending_before = line_key in (path_state.get("line_pending") or {})
    parked = path_state.get("line_parked") or {}
    if line_key in parked:
        return {"result": "already_parked",
                "trigger_id": (parked.get(line_key) or {}).get("trigger_id")}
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
    pending = path_state.setdefault("line_pending", {})
    if line_key in pending:
        entry = pending[line_key]
        return {"result": "already_pending" if pending_before else "pending",
                "trigger_id": entry.get("trigger_id"),
                "trigger_review": entry.get("trigger_review"),
                "reconcile": reconcile_face}
    if line_key in (path_state.get("line_parked") or {}):
        return {"result": "already_parked",
                "trigger_id": (path_state["line_parked"][line_key] or {}).get("trigger_id")}
    index = int((path_state.get("line_switch_index") or {}).get(line_key, 0))
    used = _line_switch_used_types(path_state, line_key)
    if index >= LINE_PARK_AFTER_SWITCHES or len(used) >= len(SWITCH_MENU):
        outcome = _park_line(artifact, line_key,
                             trigger_review=trigger_review,
                             trigger_source=trigger_source)
        outcome["reconcile"] = reconcile_face
        return outcome
    trigger_id = os.urandom(6).hex()
    window = review_path_window(
        *_line_key_parts(line_key), governance_dir=governance_dir,
        line_paths=(path_state.get("line_paths") or {}).get(line_key) or [])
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
    line_paths = list((path_state.get("line_paths") or {}).get(line_key) or [])
    used = _line_switch_used_types(path_state, line_key)
    unused = [item["id"] for item in SWITCH_MENU if item["id"] not in used]
    trigger_id = os.urandom(6).hex()
    handoff = {
        "handoff_id": os.urandom(8).hex(),
        "line_key": line_key,
        "goal_id": artifact.get("goal_id"),
        "task_ref": artifact.get("task_ref"),
        "gate": _line_key_parts(line_key)[1],
        "trigger_id": trigger_id,
        "trigger_review": trigger_review,
        "trigger_source": trigger_source,
        "reason": "line_switch_exhausted",
        "tried_paths": [_line_path_brief(item) for item in line_paths],
        "unresolved_findings": _truncate_text(
            _last_line_unresolved(path_state, line_key)),
        "suggested_switch_types": unused,
        "resume_condition": "带新的用户裁决号 DEC-<n> 或新证据号 EVD-<n> "
                            "用 goal-bridge --action path-switch --line-key "
                            "<task>:<gate> 再登记",
        "parked_at": _now_iso(),
        "accepted_at_park": _marker_from_watermark(artifact),
    }
    path_state.setdefault("line_parked", {})[line_key] = {
        "handoff": handoff,
        "parked_at": handoff["parked_at"],
        "trigger_id": trigger_id,
    }
    (path_state.get("line_pending") or {}).pop(line_key, None)
    _append_history(artifact, "line_review_parked",
                    note="line switch exhausted", line_key=line_key,
                    trigger_id=trigger_id)
    return {"result": "parked", "trigger_id": trigger_id, "handoff": handoff}


def _line_review_summary(artifact) -> dict:
    path_state = _as_path_state(artifact)
    pending = {}
    for key, entry in sorted((path_state.get("line_pending") or {}).items()):
        entry = entry if isinstance(entry, dict) else {}
        used = _line_switch_used_types(path_state, key)
        pending[key] = {
            "trigger_id": entry.get("trigger_id"),
            "trigger_review": entry.get("trigger_review"),
            "trigger_source": entry.get("trigger_source"),
            "unresolved_findings": _truncate_text(
                entry.get("unresolved_findings", "")),
            "path_window": entry.get("path_window"),
            "menu": [item for item in SWITCH_MENU if item["id"] not in used],
        }
    parked = {}
    for key, entry in sorted((path_state.get("line_parked") or {}).items()):
        handoff = entry.get("handoff") if isinstance(entry, dict) else {}
        handoff = handoff or {}
        parked[key] = {
            "trigger_id": entry.get("trigger_id") if isinstance(entry, dict) else None,
            "trigger_review": handoff.get("trigger_review"),
            "trigger_source": handoff.get("trigger_source"),
            "unresolved_findings": _truncate_text(
                handoff.get("unresolved_findings", "")),
            "parked_at": entry.get("parked_at") if isinstance(entry, dict) else None,
            "handoff": handoff,
            "menu": [],
        }
    return {
        "line_pending": pending,
        "line_parked": parked,
        "line_switch_index": dict(path_state.get("line_switch_index") or {}),
        "line_paths": {
            key: [_line_path_brief(item) for item in (records or [])]
            for key, records in (path_state.get("line_paths") or {}).items()},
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
    for item in path_state.get("paths") or []:
        tried.append(str(item.get("stagnation_evidence") or ""))
    line_keys = [line_key] if line_key else list(
        (path_state.get("line_paths") or {}).keys())
    for key in line_keys:
        for item in (path_state.get("line_paths") or {}).get(key) or []:
            tried.append(str(item.get("stagnation_evidence") or ""))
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
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _parked_line_for_record(artifact, line_key, task_ref):
    """FIX-690 §3.1 record granularity: exact by line, conservative by task."""
    parked = _as_path_state(artifact).get("line_parked") or {}
    if not isinstance(parked, dict):
        return None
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
                          "仅用户经 goal-bridge --action ruling --decision … "
                          "--authorized-by DEC-<n> 授权可恢复（authorized_by "
                          "must be an existing user decision DEC-<n> naming "
                          "this goal）",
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

    # FIX-690 §3.1 (RD-K2-M-5): a parked review line refuses its own
    # records only — other lines and the target-level public records stay
    # open.  A CLI record without --gate is conservatively refused for the
    # whole task; an adapter record (no task, no line) is allowed.
    if state == "RUNNING":
        parked_line = _parked_line_for_record(artifact, line_key, task_ref)
        if parked_line is not None:
            refusal_row("execution")
            _save(path, artifact)
            return _error(
                CODE_PATH_SWITCH_REQUIRED,
                "审查线 {0} 已停放：该线的 record 被拒（其他线照常）；"
                "出路是带新的用户裁决号 DEC-<n> 或新证据号 EVD-<n> 用 "
                "goal-bridge --action path-switch --line-key {0} 再登记，"
                "再送审".format(parked_line),
                line_key=parked_line,
                line_parked=(_as_path_state(artifact).get("line_parked")
                             or {}).get(parked_line),
            )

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
                "line_review": _line_review_summary(artifact),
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
        for line_key in (_line_review_summary(artifact)["line_pending"]):
            marker = "LINE_PENDING:{0}".format(line_key)
            if marker not in artifact_snapshot["disclosures"]:
                artifact_snapshot["disclosures"].append(marker)
                artifact_snapshot["path_review"]["disclosures"].append(marker)
        for line_key in (_line_review_summary(artifact)["line_parked"]):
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

    def refuse_resume(detail):
        artifact["unauthorized_attempts"].append({
            "kind": "resume", "state": artifact["state"],
            "at": _now_iso(), "decision": decision,
        })
        _save(path, artifact)
        return _error(CODE_UNAUTHORIZED_RESUME, detail)

    def authorize_resume():
        """FIX-690 §3.4 — authorized_by must be a real user decision row."""
        verdict = verify_user_decision(
            authorized_by, governance_dir=Path(path).parent.parent,
            scope_token=goal, task_ref=str(artifact.get("task_ref") or ""))
        if verdict["ok"]:
            return None
        return refuse_resume(
            "unauthorized_resume: authorized_by must be an existing user "
            "decision DEC-<n> naming this goal ({0})".format(
                verdict["reason"]))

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
                "authorized_by={1!r}；回滚面（{2}=off）只要求非空署名："
                "--decision reduce-scope/extend-budget/continue "
                "--authorized-by <用户署名>（恢复桥后按决定台账核对 DEC-<n>；"
                "未授权尝试已留痕）".format(decision, authorized_by, DISABLE_ENV_VAR))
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
    except StoreError as exc:
        return _error(
            CODE_LOCK_CONTENTION,
            "goal artifact lock busy ({0}) — retry the same operation "
            "(transient, disposition retryable)".format(
                exc.payload.get("detail", str(exc))))


def _validate_unresolved_findings(unresolved_findings, idea):
    text = str(unresolved_findings or "").strip()
    if not text:
        return None, "unresolved_findings must be nonempty text (FIX-690 §2.1)"
    if _normalized_idea(text) == _normalized_idea(idea):
        return None, ("unresolved_findings must name an actual unresolved "
                      "finding, not repeat the idea")
    return text, None


def validate_path_record_fields(*, trigger_id, switch_type, line,
                                unresolved_findings, trigger_review="",
                                idea=""):
    """FIX-690 §3.2/§3.8 — ONE field-shape validation for every channel.

    The task-level ``evidence-append --type 换路径`` channel and both
    path-switch levels call this pure function, so "不论哪条通道都执行
    同一套校验代码" (design §3.8).  ``line`` is ``record_only`` (the task
    line) or ``goal=<goal_id>`` (a goal-backed record); ``trigger_review``
    is optional for the target-level (budget/stagnation) records, which
    carry no review-round window.  Returns ``(fields, problem)``.
    """
    trigger_id = str(trigger_id or "").strip()
    trigger_review = str(trigger_review or "").strip()
    switch_type = str(switch_type or "").strip()
    line = str(line or "").strip()
    if not trigger_id or not _PATH_TRIGGER_ID_RE.fullmatch(trigger_id):
        return None, ("path trigger_id must be nonempty "
                      "[A-Za-z0-9][A-Za-z0-9._:-]* (got {0!r})".format(
                          trigger_id))
    if trigger_review and not _REVIEW_ROUND_RE.fullmatch(trigger_review):
        return None, ("trigger_review must be REVIEW-<task>-R<n> "
                      "(got {0!r})".format(trigger_review))
    if switch_type not in _SWITCH_IDS:
        return None, "switch_type must be one of {0}".format(list(_SWITCH_IDS))
    if line == "record_only":
        pass
    elif line.startswith("goal=") and _GOAL_ID_RE.fullmatch(line[len("goal="):]):
        pass
    else:
        return None, ("line must be record_only or goal=<goal_id> "
                      "(got {0!r})".format(line))
    unresolved, problem = _validate_unresolved_findings(
        unresolved_findings, idea)
    if problem:
        return None, problem
    return {"trigger_id": trigger_id, "trigger_review": trigger_review,
            "switch_type": switch_type, "line": line,
            "unresolved_findings": unresolved}, None


def render_path_switch_marker(fields) -> str:
    """The machine marker segment for one path record (design §3.8).

    One physical line; ``unresolved_findings`` is last so a semicolon in
    the finding text does not break the earlier fields.
    """
    return (PATH_SWITCH_MARKER_PREFIX
            + "trigger_id={trigger_id}; trigger_review={trigger_review}; "
              "switch_type={switch_type}; line={line}; "
              "unresolved_findings={unresolved_findings}").format(**fields)


def parse_path_switch_marker(text):
    """Parse the machine marker segment out of a record text, or ``None``.

    Direct-write evidence rows without this segment are readable but never
    count as a valid path record (design 5.3 item 9 / V7b's input).
    """
    match = _PATH_SWITCH_MARKER_RE.search(str(text or ""))
    return match.groupdict() if match else None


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
    artifact, err = _load_artifact(path, goal, None)
    if err is not None:
        return err
    # K-04: the line key's task part must equal this artifact's task_ref —
    # a line key naming another task would write state on the wrong line,
    # and a goal WITHOUT a task_ref has no line-level mechanism at all
    # (design §1.4: such a goal uses the task-level line).  Both are
    # refused.
    line_task, _line_gate = _line_key_parts(line_key)
    artifact_task_ref = str(artifact.get("task_ref") or "")
    if not artifact_task_ref or line_task != artifact_task_ref:
        return _error(
            CODE_SCHEMA_VIOLATION,
            "line_key task part {0!r} must equal the goal's task_ref "
            "{1!r}: the line-level mechanism needs a goal that carries a "
            "task_ref (线级机制需要目标带任务号；没有任务号的工件走任务级线)"
            .format(line_task, artifact_task_ref or "(empty)"),
            line_key=line_key)
    path_state = _as_path_state(artifact)
    line_pending = path_state.setdefault("line_pending", {})
    line_parked = path_state.setdefault("line_parked", {})
    line_index = path_state.setdefault("line_switch_index", {})
    had_pending = line_key in line_pending
    pending_before = line_pending.get(line_key)
    pending_before_review = (pending_before.get("trigger_review")
                             if isinstance(pending_before, dict) else None)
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
    pending = line_pending.get(line_key) or {}
    # DEC-651 / addendum-2 §3.1: a marker this reconcile created or
    # refreshed is not a gate — the caller only supplies the (recomputed)
    # limit round; the trigger id is written by this command.
    marker_refreshed = (not had_pending) or (
        pending.get("trigger_review") != pending_before_review)
    parked = line_parked.get(line_key) or {}
    reentry_with_new_info = had_parked or line_key in line_parked
    evidence = str(stagnation_evidence or "").strip()
    if not evidence:
        return _error(CODE_SCHEMA_VIOLATION,
                      "stagnation_evidence must be nonempty text")
    if reentry_with_new_info:
        handoff = (parked or {}).get("handoff") or {}
        new_info = _referenced_new_information(
            evidence, path_state, handoff, line_key=line_key, goal=goal,
            task_ref=artifact_task_ref, governance_dir=governance_dir)
        if not new_info["ok"]:
            return _error(CODE_SCHEMA_VIOLATION, new_info["reason"],
                          line_key=line_key)
        expected_review = handoff.get("trigger_review")
        expected_token = handoff.get("trigger_id")
    elif had_pending:
        expected_review = pending.get("trigger_review")
        expected_token = None if marker_refreshed else pending.get("trigger_id")
    else:
        # No marker before the reconcile: if this reconcile created one,
        # its round is the requirement; the id is written by this command.
        expected_review = pending.get("trigger_review")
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
        at_limit = (int(line_index.get(line_key, 0)) >= LINE_PARK_AFTER_SWITCHES
                    or len(_line_switch_used_types(path_state, line_key))
                    >= len(SWITCH_MENU))
        if at_limit and not carried["ok"]:
            _park_line(artifact, line_key, trigger_review=trigger_review,
                       trigger_source=LINE_TRIGGER_SOURCE)
            _save(path, artifact)
            return _error(
                CODE_SCHEMA_VIOLATION,
                "该线换路径次数或菜单已用尽：已停放并写线级交接；"
                "带新的用户裁决号 DEC-<n> 或新证据号 EVD-<n> 再登记"
                "（line_key={0}）".format(line_key),
                line_key=line_key,
                line_parked=artifact["path_state"]["line_parked"].get(line_key))
    path_id = str(path_id or "").strip()
    if not _PATH_ID_RE.fullmatch(path_id):
        return _error(CODE_SCHEMA_VIOLATION, "invalid path_id")
    if any(item.get("path_id") == path_id for item in path_state["paths"]):
        return _error(CODE_SCHEMA_VIOLATION, "path_id already exists in the goal's history")
    for records in (path_state.get("line_paths") or {}).values():
        if any((item or {}).get("path_id") == path_id for item in records):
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
    if any(_normalized_idea(item.get("idea")) == normalized
           for item in (path_state.get("line_paths") or {}).get(line_key) or []):
        return _error(CODE_SCHEMA_VIOLATION,
                      "idea repeats an already tried path on this line "
                      "(normalized comparison)")
    line_records = list((path_state.get("line_paths") or {}).get(line_key) or [])
    old_ids = [item.get("path_id") for item in line_records]
    index = int(line_index.get(line_key, 0)) + 1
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
    path_state["line_paths"][line_key] = line_records
    line_index[line_key] = index
    line_pending.pop(line_key, None)
    if line_key in line_parked:
        line_parked.pop(line_key, None)
    _append_history(artifact, "line_path_switch",
                    note="review_segment_limit", line_key=line_key,
                    trigger_id=token, trigger_review=trigger_review,
                    line_switch_index=index)
    artifact["revision"] = int(artifact.get("revision", 0)) + 1
    # Design §2.2: the line registration touches neither
    # ``last_recovery_revision`` nor ``checkpoint_materialized``.
    _save(path, artifact)
    return {
        "goal_id": goal, "state": artifact["state"],
        "revision": artifact["revision"],
        "line_key": line_key,
        "line_switch_index": index,
        "line_path": record,
        "line_pending": dict(path_state.get("line_pending") or {}),
        "line_parked": dict(path_state.get("line_parked") or {}),
        "path_state": path_state,
        "progress_summary": _progress_summary(artifact),
    }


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
        window = review_path_window(
            task_id, gate, governance_dir=governance_dir,
            line_paths=(_as_path_state(artifact).get("line_paths")
                        or {}).get(line_key) or [])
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
    artifact, err = _load_artifact(path, goal, None)
    if err is not None:
        return err
    path_state = _as_path_state(artifact)
    state = artifact["state"]
    pending = path_state.get("pending_switch") or {}
    handoff = path_state.get("handoff") or {}
    switch_pending = bool(path_state.get("switch_pending"))
    legacy = state in ("DRAINING", "CHECKPOINTED")
    line_key = str(line_key or "").strip()
    if line_key and not _LINE_KEY_RE.fullmatch(line_key):
        return _error(CODE_SCHEMA_VIOLATION,
                      "invalid line_key: {0!r} (expected <task>:<gate>)"
                      .format(line_key))
    allowed = ((state == "RUNNING" and switch_pending)
               or state == "PARKED" or legacy
               or (state == "RUNNING" and line_key))
    if not allowed:
        return _error(CODE_ILLEGAL_TRANSITION,
                      "path-switch applies to switch_pending RUNNING, PARKED, "
                      "or legacy DRAINING/CHECKPOINTED (state={0})".format(state))
    if artifact.get("tree_stop", {}).get("status") == "PENDING":
        return _error(
            CODE_TREE_TAIL_PENDING,
            "DSH 树尾部尚未结算：先由宿主自动 tree-settle 完成尾部，再登记 path-switch")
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
            task_ref=str(artifact.get("task_ref") or ""),
            governance_dir=governance_dir)
        if not new_info["ok"]:
            return _error(CODE_SCHEMA_VIOLATION, new_info["reason"])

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
    used = _usage_values(artifact)
    machine = ("machine evidence: reason={0}; no_result_streak={1}; "
               "used={2}; trigger_id={3}; unresolved_findings={4}").format(
                   trigger_reason,
                   (artifact.get("progress_watermark") or {}).get("no_result_streak", 0),
                   {dimension: used.get(dimension) for dimension in _BUDGET_LINE_DIMENSIONS},
                   token, unresolved_findings)
    record = _new_path_record(
        artifact, path_id=path_id, switch_type=switch_type, idea=idea,
        stagnation_evidence=evidence + "\n" + machine,
        attempted_paths=old_ids, trigger_reason=trigger_reason,
        trigger_id=token, unresolved_findings=unresolved_findings)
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
    line_faces = _read_only_line_reconcile(artifact, governance_dir)
    return _status_from_artifact(artifact, line_faces=line_faces)


def _line_keys_with_state(path_state) -> list:
    """Every line the artifact carries a record or marker for."""
    keys = set()
    for name in ("line_pending", "line_parked", "line_paths",
                 "line_path_history", "line_switch_index"):
        value = path_state.get(name)
        if not isinstance(value, dict):
            continue
        keys.update(str(key) for key in value)
    return sorted(key for key in keys if _LINE_KEY_RE.fullmatch(key)
                  and all(_line_key_parts(key)))


def _read_only_line_reconcile(artifact, governance_dir) -> dict:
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
    path_state = _as_path_state(artifact)
    artifact_lines = _line_keys_with_state(path_state)
    data = _review_event_rows(governance_dir)
    coverage = line_review_coverage(
        governance_dir, str(artifact.get("task_ref") or ""), rows=data)
    ledger_lines = (list(coverage.get("lines") or [])
                    if coverage.get("available") else [])
    lines = sorted(set(artifact_lines) | set(ledger_lines))
    multiple = None
    compare = artifact.get("state") == "RUNNING"
    if compare:
        task_ref = str(artifact.get("task_ref") or "")
        try:
            matches, _unreadable = _scan_task_artifacts(task_ref, governance_dir)
        except (OSError, ValueError):
            matches = []
        if matches:
            hook_path, _picked = _pick_task_artifact(matches)
            hook_goal = str(hook_path.stem)
            if len(matches) > 1:
                multiple = {"hook_goal_id": hook_goal,
                            "artifacts": [str(item[0]) for item in matches]}
                compare = hook_goal == str(artifact.get("goal_id") or "")
    stale = []
    unverified = []
    details = {}
    for line_key in lines:
        reconciled = reconcile_line_markers(
            artifact, line_key, governance_dir=governance_dir, write=False,
            rows=data)
        pending = (path_state.get("line_pending") or {}).get(line_key)
        pending = pending if isinstance(pending, dict) else {}
        detail = {
            "result": (reconciled.get("result") if reconciled.get("ok")
                       else "no_conclusion"),
            "trigger_review": (reconciled.get("trigger_review")
                               if reconciled.get("ok") else None),
            "trigger_id": None,
            "marker_trigger_review": pending.get("trigger_review"),
            "marker_trigger_id": pending.get("trigger_id"),
            "accepted_round": (reconciled.get("accepted_round")
                               if reconciled.get("ok") else None),
            "window": (reconciled.get("window")
                       if reconciled.get("ok") else None),
        }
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
        if line_key in (path_state.get("line_parked") or {}):
            # Parking is the line's terminal marker until new information;
            # the reconciler itself never clears or refreshes it.
            detail["parked"] = True
            continue
        if not compare:
            continue
        marker_round = _review_round_number(detail["marker_trigger_review"])
        result = detail["result"]
        if result == "pending":
            if not pending or pending.get("trigger_review") != reconciled.get(
                    "trigger_review"):
                stale.append(line_key)
        elif result == "accepted":
            accepted_round = detail["accepted_round"]
            if (path_state.get("line_paths") or {}).get(line_key):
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


def _status_from_artifact(artifact, line_faces=None) -> dict:
    """Project a loaded or just-persisted goal artifact without rereading it."""
    line_review = _line_review_summary(artifact)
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
        "line_review": line_review,
        "current_path_id": _as_path_state(artifact).get("current_path_id"),
        "disclosures": disclosures,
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
    line_review = status.get("line_review") or {}
    for line_key in sorted(line_review.get("line_pending") or {}):
        lines.append("line_pending={0}".format(line_key))
    for line_key in sorted(line_review.get("line_parked") or {}):
        lines.append("line_parked={0}".format(line_key))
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
