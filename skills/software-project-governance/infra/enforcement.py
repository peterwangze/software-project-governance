"""FEAT-095 — 动作级执法（six-boundary layered enforcement）.

DEC-330 arch 联合裁定「检查必须影响执行权限否则 advisory 无效」——本模块把
检查输出转成**动作级分层执法判定**，供 Coordinator 在六边界动作前同步调用：

  边界（BOUNDARIES，六边界）：
    dispatch-execute（派发执行）/ dispatch-review（派发审查）/
    accept-completion（接受完成）/ merge（合并 commit/组装）/
    release（发布 tag/push）/ goal-resume（goal 续跑）

  三层策略（分层执法，策略表 STRATEGY 与执行器 decide() 分离——
  新增边界/规则/阈值改表不动执行器，见 test_new_boundary_via_table_only）：
    1. 硬阻断 HARD_BLOCK（四类零漏放）：revision-mismatch（修订错配）/
       unauthorized-write（未授权写入）/ duplicate-identity（重复身份）/
       unresolved-blocking-review（相关阻塞复审未闭合——仅修复/复审/取证
       白名单通道豁免，豁免本身是策略表数据 allowlist_exempt）；
    2. 限流升级 THROTTLE：审查债预算 = Σ min(severity,5) ×
       min(age_days,30)（未闭合义务按严重性×年龄）。默认线 100 只披露并
       排期补审（不拦无关新工作）；用户明示上限经命令行核对决定记录后，
       超上限才限流新工作准入（dispatch-execute / goal-resume 两个
       admission 面）。核验失败不硬阻断（FIX-708 R9）：该次决定按默认线
       披露并在输出写 review_debt_limit_verification="unverified" 与出路，
       下次准入动作自然重试核验；
    3. 提示重建 STALE_NOTICE：展示性冷面（gate/overview/TPA/risk touch
       时效）过期 → 非阻断提示重建（exit 4，动作仍放行）。

  铁边界（违反 = FAIL，均有守护测试）：
    * scoped 语义（DEC-357 口径；DEC-592 第 (2) 条修订默认线行为）：
      硬阻断与未闭合复审按任务/通道 scoped；审查债默认线只披露并排期
      补审，用户明示上限经决定记录核验后到线才限流（仅
      dispatch-execute / goal-resume 两 admission 面）；白名单通道
      （fix/re-review/forensics）与 WIP 豁免保留；非 admission 边界无
      限流面（DEC-330 发布验证底线之一为白名单通道不被误冻）；
    * commit 前不设卡：merge 边界 wip_checkpoint=True 始终放行
      （wip-checkpoint-carve-out，优先于一切硬阻断）；
    * 不改各 Check 判定语义：本模块只消费调用方提供的 facts（检查输出
      的投影），不做任何治理检查本身；
    * fail-closed：执法器自身异常（输入类型故障/未知边界/内部错误）→
      保守阻断并披露（reason_code=enforcement-fail-closed），非放行；
    * 零漂移开关：GOVERNANCE_ENFORCEMENT=off → advisory 基线
      （一切放行、零记录、零副作用）；非法值不猜 → 保守阻断披露。

  执法降级披露（M-0 调研结论，docs/research/
  feat-095-harness-enforcement-capability-2026-10-10.md §5-§7 U1-U7；
  FEAT-099 U1 已证实并接线 dsh 宿主级）：
  本模块仍是**CLI 级判定面 + 协议级（SKILL.md「动作级执法」契约段）**；
  dsh 平台的宿主级拦截已由 FEAT-099 PoC 接线证实（lib/dsh-native/
  guard.js——自有 host row 注册 ctx.tools.guard 单调守卫，镜像本模块
  revision-mismatch 判定，策略与 deny 文案单源 = --print-strategy 投影；
  in-process 真实 dsh-tools 管线验证，活体模型会话未测如实披露）；其余
  五平台无宿主级拦截——绕过面 = 不调用本判定/无锚派发（RPG 实证
  §3.4），协议面 MUST 补位。

  CLI 出口码（三态可区分 + 提示态）：0 = ALLOW；2 = HARD_BLOCK（含
  fail-closed）；3 = THROTTLE；4 = STALE_NOTICE（非阻断提示）。
  执法记录：JSONL 追加 <record-dir>/enforcement-log.jsonl，grep 锚点
  ENFORCEMENT-ACTION，含 decision/reason_code/reason/remedy（解除路径）。

  Composition root: verify_workflow.py 只接线派发（RISK-039 thin-entry
  纪律，goal_bridge/governance_cost 模式）；stdlib-only。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "ALLOWLIST_CHANNELS",
    "BOUNDARIES",
    "ENFORCEMENT_SWITCH_ENV",
    "EXIT_ALLOW",
    "EXIT_HARD_BLOCK",
    "EXIT_STALE_NOTICE",
    "EXIT_THROTTLE",
    "HARD_BLOCK_RULES",
    "RECORD_ANCHOR",
    "RECORD_FILENAME",
    "STRATEGY",
    "STALE_SURFACES",
    "EnforcementInputError",
    "add_enforcement_check_arguments",
    "build_parser",
    "cmd_enforcement_check",
    "decide",
    "main",
    "review_debt_points",
    "switch_state",
]

# ── 事实源常量（策略表原料——执行器只读不改） ─────────────────────────

BOUNDARIES = (
    "dispatch-execute",    # ① 派发执行
    "dispatch-review",     # ② 派发审查
    "accept-completion",   # ③ 接受完成
    "merge",               # ④ 合并 commit/组装
    "release",             # ⑤ 发布 tag/push
    "goal-resume",         # ⑥ goal 续跑
)

HARD_BLOCK_RULES = (
    "revision-mismatch",
    "unauthorized-write",
    "duplicate-identity",
    "unresolved-blocking-review",
)

ALLOWLIST_CHANNELS = ("fix", "re-review", "forensics")

STALE_SURFACES = ("gate", "overview", "tpa", "risk")

ENFORCEMENT_SWITCH_ENV = "GOVERNANCE_ENFORCEMENT"

RECORD_ANCHOR = "ENFORCEMENT-ACTION"
RECORD_FILENAME = "enforcement-log.jsonl"

# ── 审查债用户上限的 facts 字段与核验分类（DEC-592 / DEC-599 / DEC-601） ──
# facts 只接受决定编号来源（没有决定行就无法机检；v2 的 user:<原话> 取消）。
REVIEW_DEBT_LIMIT_FIELD = "state.review_debt_budget_user_limit"
REVIEW_DEBT_SOURCE_FIELD = "state.review_debt_budget_source"
REVIEW_DEBT_LIMIT_UNVERIFIED = "review-debt-limit-unverified"
REVIEW_DEBT_LIMIT_READ_TIMEOUT = "review-debt-limit-read-timeout"
REVIEW_DEBT_LIMIT_READ_ERROR = "review-debt-limit-read-error"
_REVIEW_DEBT_SOURCE_RE = re.compile(r"^DEC-\d+$")
_SOURCE_FIELD_KEY = "review_debt_budget_source"
_LIMIT_FIELD_KEY = "review_debt_budget_user_limit"

# 连续超线次数按 8 KiB 从日志尾倒读（v4a 1.3：成本只与连续段相关）。
_STREAK_BLOCK_BYTES = 8192

EXIT_ALLOW = 0
EXIT_HARD_BLOCK = 2
EXIT_THROTTLE = 3
EXIT_STALE_NOTICE = 4

DECISION_ALLOW = "ALLOW"
DECISION_HARD_BLOCK = "HARD_BLOCK"
DECISION_THROTTLE = "THROTTLE"
DECISION_STALE_NOTICE = "STALE_NOTICE"

_MODE_ENFORCED = "enforced"
_MODE_ADVISORY = "advisory-baseline"

_SWITCH_OFF_WORDS = {"off", "0", "false", "disabled", "no"}
_SWITCH_ON_WORDS = {"on", "1", "true", "enabled", "yes"}


class EnforcementInputError(Exception):
    """Facts/strategy shape violation — the enforcer fails CLOSED on it.

    ``field`` names the offending facts path (fail-closed remedy 指名字段：
    调用方能按字段修正，而不是只看到笼统的 "fix the input").
    """

    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


class _EnforcementLogError(Exception):
    """The enforcement log could not be read/parsed (streak = null)."""


# ── 策略表（DATA——新增边界/规则/阈值改这里，不动执行器） ─────────────

_RULES = (
    {
        "id": "revision-mismatch",
        "allowlist_exempt": False,
        "reason": "dispatch targets revision {revision} but the governed "
                  "expected revision for {task_id} is {expected}",
        "remedy": "re-align the dispatch revision with the governed "
                  "expected revision (re-read hot facts via "
                  "governance-bootstrap, or advance the expected revision "
                  "through the governed writer first)",
    },
    {
        "id": "unauthorized-write",
        "allowlist_exempt": False,
        "reason": "actor {actor} is not authorized for write path(s) "
                  "{paths}",
        "remedy": "route the write through the agent holding the file "
                  "lock / authorized writer, or extend authorization via "
                  "the governed path first",
    },
    {
        "id": "duplicate-identity",
        "allowlist_exempt": False,
        "reason": "actor identity {actor} is already active",
        "remedy": "release the stale identity/lock (agent-locks release) "
                  "or dispatch under a unique identity",
    },
    {
        "id": "unresolved-blocking-review",
        # scoped 豁免是表数据：修复/复审/取证通道是闭合阻塞复审的路径，
        # 冻结它们会死锁 M7.4 T1 复审必达——白名单只豁免本规则与限流，
        # 不豁免其余硬阻断（修订错配的 re-review 派发仍被拒）。
        "allowlist_exempt": True,
        "reason": "task {task_id} has an unresolved blocking review",
        "remedy": "close the blocking review first (same-Reviewer "
                  "re-review round+1, behavior-protocol M7.4 T1); the "
                  "fix/re-review/forensics channels stay open",
    },
)

_ADMISSION_BOUNDARIES = ("dispatch-execute", "goal-resume")

STRATEGY = {
    "switch_env": ENFORCEMENT_SWITCH_ENV,
    "record_anchor": RECORD_ANCHOR,
    "record_filename": RECORD_FILENAME,
    "boundaries": {
        boundary: {
            "hard_block": True,
            "throttle": ("review-debt-budget"
                         if boundary in _ADMISSION_BOUNDARIES else None),
            "stale_notice": True,
        }
        for boundary in BOUNDARIES
    },
    "hard_block_rules": [dict(rule) for rule in _RULES],
    "thresholds": {"review_debt_budget": 100},
    # DEC-601 第 (1) 项：策略投影的语义字段——默认线只披露（disclose_only），
    # 经核验的用户上限到线才限流（throttle）。thresholds.review_debt_budget
    # 仍是默认披露线 100。
    "review_debt_budget_semantics": {
        "default_line": "disclose_only",
        "user_limit": "throttle",
    },
    "staleness_days": {surface: 7 for surface in STALE_SURFACES},
    "allowlist_channels": list(ALLOWLIST_CHANNELS),
    # commit 前不设卡：merge 边界的 WIP checkpoint 始终放行（铁边界，
    # 优先于一切硬阻断——执行器只消费本表数据）。
    "wip_carve_out_boundary": "merge",
}


# ── 执行器（GENERIC——只消费策略表与 facts，无边界特判分支） ──────────

def switch_state(value):
    """Resolve the enforcement switch word → 'on' | 'off' | None (invalid).

    非法值不猜（behavior_profile 词表模式）：空/未设 = on（默认执法）；
    词表内 = on/off；词表外 = None → 调用方保守阻断并披露。
    """
    word = (value or "").strip().lower()
    if not word:
        return "on"
    if word in _SWITCH_OFF_WORDS:
        return "off"
    if word in _SWITCH_ON_WORDS:
        return "on"
    return None


def _obligation_score(item):
    """One obligation's debt contribution: clamp(severity,1,5) × clamp(age,0,30)."""
    return (_clamp(_num(item.get("severity", 1)), 1, 5)
            * _clamp(_num(item.get("age_days", 0)), 0, 30))


def review_debt_points(obligations):
    """审查债预算 = Σ clamp(severity,1,5) × clamp(age_days,0,30)."""
    return sum(_obligation_score(item) for item in obligations or [])


def _accepted_limit_receipt(receipt):
    """Return the verification failure receipt when it has the accepted shape.

    One predicate for both the ``_decide`` guard and ``decide``'s fail-closed
    branch (FIX-708 RNB3 N-1): only ``ok=false`` with non-empty string
    reason_code/reason/remedy is the verification function's receipt.
    """
    if (isinstance(receipt, dict) and receipt.get("ok") is False
            and all(isinstance(receipt.get(key), str) and receipt.get(key).strip()
                    for key in ("reason_code", "reason", "remedy"))):
        return receipt
    return None


def decide(facts, strategy=None, verified_user_limit=None,
           limit_verification_unverified=None):
    """Judge one boundary action from facts — pure, synchronous, fast.

    ``verified_user_limit`` is the CLI-verified user limit (DEC-592):
    the pure executor never trusts ``state.review_debt_budget_user_limit``
    by itself — a facts payload carrying that field without the verified
    keyword fails CLOSED on limit-applicable actions (DEC-609: 上限可以生效
    的动作才适用；WIP 提交、白名单通道、非准入边界不核验，按默认线判定，
    绕过 CLI 不会被静默放行仅指适用动作).

    ``limit_verification_unverified`` is the CLI's failed-verification
    receipt (FIX-708 R9, design §7). When supplied, the limit fields are
    treated as unverified rather than a bypass: the action is judged on the
    default disclosure line and the decision attaches the receipt's reason,
    remedy and disclosure keys itself (FIX-708 RNB3 N-3). Only the
    verification function's ``ok=false`` receipt shape is accepted, and it
    cannot coexist with a verified user limit (FIX-708 R9N N-7).

    Returns a decision dict (decision / reason_code / reason / remedy /
    debt_points / review_debt / limit_applicable / stale_surfaces /
    boundary / channel / task_id / actor / mode, plus the four
    ``review_debt_limit_*`` keys when an unverified receipt was accepted).  ANY internal fault
    (shape violation, unknown boundary under the active strategy,
    unexpected error) fails CLOSED: conservative HARD_BLOCK with
    reason_code=enforcement-fail-closed and a disclosure — never a silent
    allow.
    """
    table = strategy if strategy is not None else STRATEGY
    try:
        payload = _decide(facts, table,
                          verified_user_limit=verified_user_limit,
                          limit_verification_unverified=limit_verification_unverified)
    except Exception as exc:  # fail-closed：执法器异常保守阻断并披露
        field = getattr(exc, "field", None)
        reason = (
            "enforcer fault — conservative block (fail-closed): "
            f"{type(exc).__name__}: {exc}")
        remedy = ("fix the enforcement input (facts/strategy shape) "
                  "or report the enforcer fault; do not retry the "
                  "blocked action as-is")
        if field:
            reason = f"{reason} [field: {field}]"
            remedy = (f"fix the enforcement input field {field} "
                      "(facts/strategy shape) or report the enforcer "
                      "fault; do not retry the blocked action as-is")
        try:
            limit_applicable = _limit_applies_to(facts, table)
        except Exception:
            limit_applicable = True  # unclassifiable facts stay fail-closed
        payload = {
            "decision": DECISION_HARD_BLOCK,
            "reason_code": "enforcement-fail-closed",
            "reason": reason,
            "remedy": remedy,
            "boundary": _safe_boundary(facts),
            "channel": _safe_channel(facts),
            "task_id": _safe_task_id(facts),
            "actor": _safe_actor(facts),
            "limit_applicable": limit_applicable,
            "debt_points": None,
            "review_debt": None,
            "stale_surfaces": [],
            "mode": _MODE_ENFORCED,
        }
        # FIX-708 RNB3 N-1: a valid receipt is still disclosed when the
        # executor faults — the shape predicate is the same one _decide uses,
        # so an invalid receipt cannot raise outside the try/except.
        receipt = _accepted_limit_receipt(limit_verification_unverified)
        if receipt is not None:
            payload = _attach_limit_verification(payload, receipt)
        return payload
    # R9N review N-6: the decision that accepts the failure receipt attaches
    # its four disclosure keys itself, so a direct caller cannot silently
    # drop the unverified limit. The CLI must not write them a second time.
    receipt = _accepted_limit_receipt(limit_verification_unverified)
    if receipt is not None:
        payload = _attach_limit_verification(payload, receipt)
    return payload


def _decide(facts, table, *, verified_user_limit=None,
            limit_verification_unverified=None):
    if not isinstance(facts, dict):
        raise EnforcementInputError("facts must be a JSON object",
                                    field="facts")
    boundary = facts.get("boundary")
    if not isinstance(boundary, str) or boundary not in table["boundaries"]:
        raise EnforcementInputError(
            f"unknown boundary {boundary!r} — not in the strategy table",
            field="boundary")
    action = facts.get("action") or {}
    state = facts.get("state") or {}
    if not isinstance(action, dict) or not isinstance(state, dict):
        raise EnforcementInputError("action/state must be objects",
                                    field="action/state")

    # 上限字段只认 CLI 核验过的关键字；直接调用 decide 绕过 CLI 时
    # fail-closed（设计 v3 1.2.1：绕过 CLI 不被静默放行）。例外是 CLI
    # 产出的核验失败回执（limit_verification_unverified）：那表示核验已
    # 尝试并失败，动作按默认线放行并披露。上限不可能生效的动作不读台账，
    # 也不因字段存在而阻断（DEC-609）。
    limit_applicable = _limit_applies_to(facts, table)
    if limit_verification_unverified is not None:
        # N-7: only the verification function's failure receipt is accepted,
        # and it cannot coexist with a verified limit.
        if _accepted_limit_receipt(limit_verification_unverified) is None:
            raise EnforcementInputError(
                "limit_verification_unverified must be the verification "
                "failure receipt (a mapping with ok=false and non-empty "
                "reason_code/reason/remedy)",
                field=REVIEW_DEBT_LIMIT_FIELD)
        if verified_user_limit is not None:
            raise EnforcementInputError(
                "a verified user limit and an unverified failure receipt "
                "are mutually exclusive",
                field=REVIEW_DEBT_LIMIT_FIELD)
    if ((_LIMIT_FIELD_KEY in state or _SOURCE_FIELD_KEY in state)
            and limit_applicable
            and verified_user_limit is None
            and limit_verification_unverified is None):
        raise EnforcementInputError(
            "facts carry state.review_debt_budget_user_limit but no "
            "CLI-verified limit or unverified failure receipt was supplied — "
            "the user limit must be verified against its decision record by "
            "enforcement-check",
            field=REVIEW_DEBT_LIMIT_FIELD)
    if verified_user_limit is not None:
        if (isinstance(verified_user_limit, bool)
                or not isinstance(verified_user_limit, int)
                or verified_user_limit <= 0):
            raise EnforcementInputError(
                "verified_user_limit must be a positive integer",
                field=REVIEW_DEBT_LIMIT_FIELD)
    limit_source = _limit_source(state, verified_user_limit)

    channel = action.get("channel", "normal")
    task_id = action.get("task_id")
    actor = action.get("actor")
    _require_str(channel, "action.channel", field="action.channel")
    _require_opt_str(task_id, "action.task_id", field="action.task_id")
    _require_opt_str(actor, "action.actor", field="action.actor")

    # 铁边界：WIP checkpoint commit 始终放行（表数据驱动，优先于硬阻断）。
    wip = action.get("wip_checkpoint", False)
    if not isinstance(wip, bool):
        raise EnforcementInputError("action.wip_checkpoint must be a bool",
                                    field="action.wip_checkpoint")
    if wip and boundary == table.get("wip_carve_out_boundary"):
        # 优先于一切：即使 review_obligations 形状坏了也放行；形状好时带上
        # review_debt 披露，让决定输出保持同一形状。
        review_debt = None
        debt_points = None
        try:
            obligations = state.get("review_obligations", [])
            _require_obligations(obligations)
            debt_points = review_debt_points(obligations)
            review_debt = _review_debt_view(
                table, obligations, debt_points, verified_user_limit,
                limit_source)
        except EnforcementInputError:
            review_debt = None
            debt_points = None
        return _decision(
            DECISION_ALLOW, boundary, action,
            reason_code="wip-checkpoint-carve-out",
            reason="WIP checkpoint commit — commit 前不设卡，始终放行",
            remedy="proceed; the assembled-commit face still applies the "
                   "full layered strategy",
            debt_points=debt_points,
            review_debt=review_debt,
            limit_applicable=limit_applicable)

    allowlist = tuple(table.get("allowlist_channels", ()))
    allowed_by_channel = channel in allowlist

    # 审查债读数：默认线（无用户上限）或已核验用户上限；所有决定都带
    # review_debt（DEC-592：决定输出带用户上限状态与连续超线次数，
    # over_line_streak 由 CLI 在写记录前回填）。
    obligations = state.get("review_obligations", [])
    _require_obligations(obligations)
    debt = review_debt_points(obligations)
    review_debt = _review_debt_view(
        table, obligations, debt, verified_user_limit, limit_source)

    # 第 1 层：硬阻断四类零漏放（表顺序求值，首个命中即断）。
    for rule in table["hard_block_rules"]:
        hit = _rule_hit(rule["id"], action, state, table)
        if hit is None:
            continue
        if rule.get("allowlist_exempt") and allowed_by_channel:
            continue  # scoped：白名单通道豁免（数据位），其余规则不豁免
        details = hit
        return _decision(
            DECISION_HARD_BLOCK, boundary, action,
            reason_code=rule["id"],
            reason=rule["reason"].format(**details),
            remedy=rule["remedy"],
            debt_points=debt,
            review_debt=review_debt,
            limit_applicable=limit_applicable,
            details=details)

    # 第 2 层：只有「已核验的用户上限」在适用动作上到线才限流
    # （DEC-592 第 (2) 条；适用面与 _limit_applies_to 同源，DEC-609）。
    row = table["boundaries"][boundary]
    if (limit_applicable
            and verified_user_limit is not None
            and debt > verified_user_limit):
        return _decision(
            DECISION_THROTTLE, boundary, action,
            reason_code="review-debt-budget-exceeded",
            reason=f"review-debt {debt} exceeds the verified user limit "
                   f"{verified_user_limit} ({limit_source}; unclosed "
                   f"obligations, severity×age)",
            remedy="close overdue review obligations ("
                   f"{_top_obligations_text(obligations)}) to bring the "
                   f"review debt under the user limit "
                   f"{verified_user_limit}; the fix/re-review/forensics "
                   "channels stay open",
            debt_points=debt,
            review_debt=review_debt,
            limit_applicable=limit_applicable)

    # 默认线只披露并排期补审：over=true 时记录披露与最高债义务，但继续
    # 第 3 层（不提前返回，冷面提示不能被跳过）。
    over = review_debt["over"]

    # 第 3 层：展示性冷面过期 → 提示重建（非阻断）。
    stale = _stale_surfaces(state, table)
    if row.get("stale_notice") and stale:
        remedy = ("rebuild the stale display surface(s) (Gate 表/项目"
                  "总览/TPA/风险 face refresh) before relying on them; "
                  "the action itself remains permitted")
        if over:
            remedy = (f"{remedy}; also schedule re-reviews for the "
                      f"highest-debt obligations "
                      f"({_top_obligations_text(obligations)})")
        return _decision(
            DECISION_STALE_NOTICE, boundary, action,
            reason_code="stale-display-surface",
            reason=f"display surface(s) {stale} stale (touch age over "
                   f"the per-surface staleness budget)",
            remedy=remedy,
            debt_points=debt,
            review_debt=review_debt,
            stale_surfaces=stale,
            limit_applicable=limit_applicable)

    if over:
        return _decision(
            DECISION_ALLOW, boundary, action,
            remedy="schedule re-reviews for the highest-debt obligations "
                   f"({_top_obligations_text(obligations)}); the default "
                   "review-debt line only discloses — admission proceeds",
            debt_points=debt,
            review_debt=review_debt,
            limit_applicable=limit_applicable)
    return _decision(DECISION_ALLOW, boundary, action,
                     debt_points=debt, review_debt=review_debt,
                     limit_applicable=limit_applicable)


def _limit_applies_to(facts, table=None):
    """True when a verified user limit can take effect on this action.

    DEC-609 items (1)-(2): the strategy table is the single source — the
    boundary row must carry the review-debt throttle, the channel must not
    be allowlisted, and the WIP carve-out exempts only the table's
    ``wip_carve_out_boundary`` (merge).  An admission action carrying a
    ``wip_checkpoint`` marker is therefore still limit-applicable.
    Everything else never reads the decision ledger and stays on the
    default line.  Facts we cannot classify remain on the fail-closed side.
    """
    table = table if table is not None else STRATEGY
    if not isinstance(facts, dict):
        return True
    boundary = facts.get("boundary")
    if not isinstance(boundary, str):
        return False
    rows = table.get("boundaries")
    row = rows.get(boundary) if isinstance(rows, dict) else None
    if not isinstance(row, dict):
        return False
    if row.get("throttle") != "review-debt-budget":
        return False
    action = facts.get("action")
    if not isinstance(action, dict):
        return True
    if (action.get("wip_checkpoint") is True
            and boundary == table.get("wip_carve_out_boundary")):
        return False
    channel = action.get("channel", "normal")
    if not isinstance(channel, str):
        return True
    if channel in tuple(table.get("allowlist_channels", ())):
        return False
    return True


def _limit_fields_disclosure(facts):
    """Disclose limit fields declared on a limit-inapplicable action (P3-c).

    DEC-609 item (2) keeps these actions on the default line without a
    ledger read.  The fields are therefore neither verified nor applied —
    but an invalid or forged declaration must not vanish silently.  Returns
    None when the action carries neither field.
    """
    state = facts.get("state") if isinstance(facts, dict) else None
    if not isinstance(state, dict):
        return None
    present = [key for key in (_LIMIT_FIELD_KEY, _SOURCE_FIELD_KEY)
               if key in state]
    if not present:
        return None
    fields = " / ".join(f"state.{key}" for key in present)
    return (f"{fields} not verified on this action: the user limit only "
            "applies to actions where it can take effect (the boundary row "
            "carries the review-debt throttle, the channel is not "
            "allowlisted, and the WIP carve-out boundary does not apply); "
            "this action was judged on the default line")


def _limit_source(state, verified_user_limit):
    if verified_user_limit is None:
        return None
    source = state.get(_SOURCE_FIELD_KEY)
    return source if isinstance(source, str) and source else None


def _review_debt_view(table, obligations, debt, verified_user_limit, source):
    line = _num(table["thresholds"]["review_debt_budget"])
    if verified_user_limit is not None:
        active = verified_user_limit
        limit_state = "set"
    else:
        active = line
        limit_state = "unset"
        source = None
    over = debt > active
    view = {
        "line": line,
        "debt_points": debt,
        "over": over,
        "limit_state": limit_state,
        "user_limit": verified_user_limit,
        "source": source,
        "disclosure": None,
        "over_line_streak": None,
    }
    if over:
        top = _top_obligations_text(obligations)
        if limit_state == "set":
            view["disclosure"] = (
                f"review-debt {debt} exceeds the verified user limit "
                f"{active} ({source}); non-allowlisted new-work admission "
                "is throttled at this line (the fix/re-review/forensics "
                "channels stay open). Highest-debt obligations: "
                f"{top}")
        else:
            view["disclosure"] = (
                f"review-debt {debt} exceeds the default disclosure line "
                f"{active} — the default line only discloses and schedules "
                "rework; new-work admission is not blocked. Highest-debt "
                f"obligations: {top}")
    return view


def _top_obligations_text(obligations, limit=3):
    scored = [(_obligation_score(item), item) for item in obligations or []]
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("id") or "")))
    parts = []
    for _, item in scored[:limit]:
        label = str(item.get("id") or "<no-id>")
        parts.append(
            f"{label}(severity={item.get('severity', 1)}, "
            f"age_days={item.get('age_days', 0)})")
    return ", ".join(parts) if parts else "<no obligations>"


def _rule_hit(rule_id, action, state, table):
    """Return formatted details dict when the rule fires, else None.

    类型校验失败在这里抛 EnforcementInputError → decide() 的 fail-closed
    包装捕获（保守阻断披露，绝不静默放行）。
    """
    if rule_id == "revision-mismatch":
        revision = action.get("revision")
        if revision is None:
            return None
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise EnforcementInputError(
                "action.revision must be an int when present",
                field="action.revision")
        expected_map = state.get("expected_revision", {})
        if not isinstance(expected_map, dict):
            raise EnforcementInputError(
                "state.expected_revision must be an object",
                field="state.expected_revision")
        for key, value in expected_map.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise EnforcementInputError(
                    f"state.expected_revision[{key!r}] must be an int",
                    field=f"state.expected_revision[{key!r}]")
        task_id = action.get("task_id")
        if task_id is None or task_id not in expected_map:
            return None
        expected = expected_map[task_id]
        if revision == expected:
            return None
        return {"revision": revision, "task_id": task_id,
                "expected": expected}

    if rule_id == "unauthorized-write":
        paths = action.get("write_paths")
        if not paths:
            return None
        if (not isinstance(paths, list)
                or not all(isinstance(p, str) for p in paths)):
            raise EnforcementInputError(
                "action.write_paths must be a list of strings",
                field="action.write_paths")
        writers = state.get("authorized_writers", {})
        if not isinstance(writers, dict):
            raise EnforcementInputError(
                "state.authorized_writers must be an object",
                field="state.authorized_writers")
        actor = action.get("actor")
        patterns = writers.get(actor) or []
        if (not isinstance(patterns, list)
                or not all(isinstance(p, str) for p in patterns)):
            raise EnforcementInputError(
                "authorized_writers patterns must be a list of strings",
                field="state.authorized_writers")
        denied = [p for p in paths
                  if not any(fnmatch.fnmatch(p, pat) for pat in patterns)]
        if not denied:
            return None
        return {"actor": actor, "paths": denied}

    if rule_id == "duplicate-identity":
        actor = action.get("actor")
        if actor is None:
            return None
        active = state.get("active_identities", [])
        if (not isinstance(active, list)
                or not all(isinstance(a, str) for a in active)):
            raise EnforcementInputError(
                "state.active_identities must be a list of strings",
                field="state.active_identities")
        if actor not in active:
            return None
        return {"actor": actor}

    if rule_id == "unresolved-blocking-review":
        reviews = state.get("unresolved_reviews", [])
        if not isinstance(reviews, list):
            raise EnforcementInputError(
                "state.unresolved_reviews must be a list",
                field="state.unresolved_reviews")
        task_id = action.get("task_id")
        for review in reviews:
            if not isinstance(review, dict):
                raise EnforcementInputError(
                    "unresolved_reviews entries must be objects",
                    field="state.unresolved_reviews")
            if (review.get("blocking") is True
                    and review.get("closed") is not True
                    and review.get("task_id") == task_id):
                return {"task_id": task_id}
        return None

    raise EnforcementInputError(f"unknown hard-block rule {rule_id!r}")


def _stale_surfaces(state, table):
    ages = state.get("surface_age_days", {})
    if not isinstance(ages, dict):
        raise EnforcementInputError(
            "state.surface_age_days must be an object",
            field="state.surface_age_days")
    budgets = table.get("staleness_days", {})
    stale = []
    for surface, budget in budgets.items():
        age = ages.get(surface)
        if age is None:
            continue
        if isinstance(age, bool) or not isinstance(age, (int, float)):
            raise EnforcementInputError(
                f"surface_age_days[{surface!r}] must be a number",
                field=f"state.surface_age_days[{surface!r}]")
        if _num(age) > _num(budget):
            stale.append(surface)
    return stale


def _decision(decision, boundary, action, reason_code=None, reason="",
              remedy="", debt_points=None, review_debt=None,
              stale_surfaces=None, details=None, limit_applicable=None):
    payload = {
        "decision": decision,
        "boundary": boundary,
        "channel": action.get("channel", "normal"),
        "task_id": action.get("task_id"),
        "actor": action.get("actor"),
        "limit_applicable": limit_applicable,
        "reason_code": reason_code,
        "reason": reason,
        "remedy": remedy,
        "debt_points": debt_points,
        "review_debt": review_debt,
        "stale_surfaces": stale_surfaces or [],
        "mode": _MODE_ENFORCED,
    }
    if details is not None:
        payload["details"] = details
    return payload


def _require_obligations(items):
    if not isinstance(items, list):
        raise EnforcementInputError(
            "state.review_obligations must be a list",
            field="state.review_obligations")
    for item in items:
        if not isinstance(item, dict):
            raise EnforcementInputError(
                "review_obligations entries must be objects",
                field="state.review_obligations")
        for key in ("severity", "age_days"):
            value = item.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise EnforcementInputError(
                    f"review_obligations {key!r} must be a number",
                    field=f"state.review_obligations[].{key}")


def _clamp(value, low, high):
    return max(low, min(high, value))


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EnforcementInputError(f"expected a number, got {value!r}")
    return value


def _require_str(value, name, field=None):
    if not isinstance(value, str):
        raise EnforcementInputError(f"{name} must be a string", field=field)


def _require_opt_str(value, name, field=None):
    if value is not None and not isinstance(value, str):
        raise EnforcementInputError(f"{name} must be a string or null",
                                    field=field)


def _safe_boundary(facts):
    try:
        value = facts.get("boundary") if isinstance(facts, dict) else None
        return value if isinstance(value, str) else None
    except Exception:
        return None


def _safe_channel(facts):
    return _safe_action_key(facts, "channel", "normal")


def _safe_task_id(facts):
    return _safe_action_key(facts, "task_id", None)


def _safe_actor(facts):
    return _safe_action_key(facts, "actor", None)


def _safe_action_key(facts, key, default):
    try:
        action = facts.get("action")
        if isinstance(action, dict):
            value = action.get(key, default)
            return value if isinstance(value, str) else default
    except Exception:
        pass
    return default


# ── CLI 面（cmd_enforcement_check——verify_workflow.py 薄接线派发） ────

_EXIT_BY_DECISION = {
    DECISION_ALLOW: EXIT_ALLOW,
    DECISION_HARD_BLOCK: EXIT_HARD_BLOCK,
    DECISION_THROTTLE: EXIT_THROTTLE,
    DECISION_STALE_NOTICE: EXIT_STALE_NOTICE,
}


def _strategy_public(table=None):
    table = table or STRATEGY
    return {
        "boundaries": {
            boundary: {
                "hard_block": row.get("hard_block", True),
                "throttle": row.get("throttle"),
                "stale_notice": bool(row.get("stale_notice")),
            }
            for boundary, row in table["boundaries"].items()
        },
        # FEAT-099 D2（裁定 b）：reason/remedy 模板随投影发布——宿主侧
        # JS 判定器（lib/dsh-native/guard.js）以本投影为策略与 deny 文案
        # 的单源；投影字节断言（fixture ≡ --print-strategy stdout）守护
        # 漂移。判定语义零改动：这里只投影数据，不新增逻辑。
        "hard_block_rules": [
            {"id": rule["id"], "reason": rule["reason"], "remedy": rule["remedy"]}
            for rule in table["hard_block_rules"]
        ],
        "thresholds": dict(table["thresholds"]),
        "review_debt_budget_semantics": dict(
            table.get("review_debt_budget_semantics", {})),
        "staleness_days": dict(table["staleness_days"]),
        "allowlist_channels": list(table.get("allowlist_channels", ())),
        "wip_carve_out_boundary": table.get("wip_carve_out_boundary"),
        "switch_env": table.get("switch_env", ENFORCEMENT_SWITCH_ENV),
        "record_anchor": table.get("record_anchor", RECORD_ANCHOR),
        "exit_codes": {
            "ALLOW": EXIT_ALLOW,
            "HARD_BLOCK": EXIT_HARD_BLOCK,
            "THROTTLE": EXIT_THROTTLE,
            "STALE_NOTICE": EXIT_STALE_NOTICE,
        },
    }


def _emit(payload, record_dir, record_filename=None):
    """Print machine JSON + human stderr line; append the grep-able record.

    记录失败不吞不炸：披露到 payload.record_error（决定已保守作出）。
    """
    row = dict(payload)
    row["anchor"] = RECORD_ANCHOR
    row["ts"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    try:
        name = record_filename or RECORD_FILENAME
        target = Path(record_dir)
        target.mkdir(parents=True, exist_ok=True)
        with open(target / name, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:
        payload = dict(payload)
        write_error = (
            f"enforcement record not written: {type(exc).__name__}: {exc}")
        existing = payload.get("record_error")
        payload["record_error"] = (
            f"{existing}; {write_error}" if existing else write_error)
    print(json.dumps(payload, ensure_ascii=False))
    # FIX-708 R9N N-4: a human reading only this line must see that the limit
    # was not verified — the top-level reason_code is empty on an ALLOW.
    verification = (""
                    if payload.get("review_debt_limit_verification") != "unverified"
                    else (" :: review-debt user limit unverified ("
                          f"{payload.get('review_debt_limit_reason_code')}) — "
                          "judged on the default disclosure line; the next "
                          "admission retries verification"))
    print(
        f"[{RECORD_ANCHOR}] boundary={payload.get('boundary')} "
        f"decision={payload.get('decision')} "
        f"reason_code={payload.get('reason_code')} :: "
        f"{payload.get('reason')} :: remedy: {payload.get('remedy')}"
        f"{verification}",
        file=sys.stderr)
    return payload


def _verify_user_limit(facts, governance_dir=None, repo_root=None, *,
                       timeout_seconds=10.0):
    """Verify a self-declared user limit against its decision record.

    Scope (DEC-599 item (2)): the hot decision backend plus the archive
    decision volumes; only record rows (first cell starts with the id)
    count; exactly one across the merged scope.  Returns one of:

      * ``{"ok": True, "limit": N|None, "source": "DEC-n"|None,
        "disclosures": [...]}``
      * ``{"ok": False, "reason_code": ..., "reason": ..., "remedy": ...,
        "disclosures": [...]}`` — failure classes: unverified /
        read-timeout (retryable: lock contention or mid-read authority
        switch) / read-error (environment/path).  The CLI no longer blocks
        on these (FIX-708 R9): it keeps the receipt in the decision output
        (``review_debt_limit_verification = "unverified"``) and judges the
        action on the default disclosure line; the next admission retries
        verification.

    Both fields absent means "no user limit" — no I/O happens and the
    normal judgment continues.
    """
    state = facts.get("state") if isinstance(facts, dict) else None
    if not isinstance(state, dict):
        return _limit_ok(None, None, [])
    has_limit = _LIMIT_FIELD_KEY in state
    has_source = _SOURCE_FIELD_KEY in state
    if not has_limit and not has_source:
        return _limit_ok(None, None, [])
    if has_limit != has_source:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            "review-debt user limit needs both fields together: "
            f"{REVIEW_DEBT_LIMIT_FIELD} and {REVIEW_DEBT_SOURCE_FIELD} "
            "(exactly one is missing)",
            f"facts 需同时携带 {REVIEW_DEBT_LIMIT_FIELD}（正整数）与 "
            f"{REVIEW_DEBT_SOURCE_FIELD}（DEC-<number>，当前缺一个）；"
            "由协调者更正 facts")
    limit = state.get(_LIMIT_FIELD_KEY)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"{REVIEW_DEBT_LIMIT_FIELD} must be a positive integer in "
            f"Arabic digits (got {limit!r}; booleans and strings are not "
            "accepted)",
            f"facts 的 {REVIEW_DEBT_LIMIT_FIELD} 需为正整数（如 50），并让 "
            f"{REVIEW_DEBT_SOURCE_FIELD} 指向正文含同一阿拉伯数字 token 的"
            "决定记录；由协调者修正 facts")
    source = state.get(_SOURCE_FIELD_KEY)
    if (not isinstance(source, str)
            or _REVIEW_DEBT_SOURCE_RE.fullmatch(source) is None):
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"{REVIEW_DEBT_SOURCE_FIELD} must be a decision id matching "
            f"DEC-<number> (got {source!r}); user:<quote> forms cannot be "
            "machine-verified and are not accepted",
            f"facts 的 {REVIEW_DEBT_SOURCE_FIELD} 需指向承载该上限的决定编号"
            f"（DEC-<number>），并保持 {REVIEW_DEBT_LIMIT_FIELD} 为正整数；"
            "由协调者修正 facts")

    gov_dir = _resolve_governance_dir(governance_dir, repo_root)
    # DEC-608 item (4) / review G: a missing governance dir is a read error
    # BEFORE any reader runs — read_snapshot would create the lock directory
    # (governance_store._TargetLock mkdir), so this path must stay zero-write.
    # DEC-609 N2: the stat itself may raise (permission/IO errors other than
    # ENOENT/ENOTDIR) — that must surface as a read-error receipt the CLI
    # discloses on the default line (FIX-708 R9N N-5), not escape as a
    # traceback.
    try:
        gov_dir_ok = gov_dir.is_dir()
    except OSError as exc:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"governance directory cannot be inspected: {gov_dir} "
            f"({type(exc).__name__}: {exc})",
            f"检查治理目录路径（{gov_dir}）与读取权限；"
            f"{REVIEW_DEBT_SOURCE_FIELD} 指向的决定记录当前读不到")
    if not gov_dir_ok:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"governance directory is missing or not a directory: {gov_dir}",
            f"检查治理目录路径（{gov_dir}）与读取权限；"
            f"{REVIEW_DEBT_SOURCE_FIELD} 指向的决定记录当前读不到")
    try:
        hot_matches = _hot_limit_matches(gov_dir, source, timeout_seconds)
        archive_matches, disclosures = _archive_limit_matches(gov_dir, source)
    except _LimitReadError as exc:
        return _limit_failure(exc.reason_code, exc.reason, exc.remedy)
    except Exception as exc:  # 读取面任何意外按环境错误处理（披露，不硬阻断）
        return _limit_failure(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"decision snapshot read failed unexpectedly under {gov_dir}: "
            f"{type(exc).__name__}: {exc}",
            f"检查治理路径与读取权限（{gov_dir}）")

    matches = hot_matches + archive_matches
    if not matches:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"no decision record with id {source} in the hot decision log "
            "or the archive volumes (found 0 record rows; exactly one is "
            "required)",
            f"核对 {REVIEW_DEBT_SOURCE_FIELD}：该编号必须恰好点名一条记录行"
            f"（首格以该编号开头，见 {gov_dir}/decision-log.md 或其归档卷）；"
            f"{REVIEW_DEBT_LIMIT_FIELD} 须为正整数",
            disclosures=disclosures)
    if len(matches) > 1:
        locations = ", ".join(
            f"{match.get('origin')}:{match.get('file')}:"
            f"{match.get('line', '?')}" for match in matches)
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"review-debt limit source {source} is duplicate: found "
            f"{len(matches)} record rows across the hot decision log and "
            f"archive volumes ({locations}); exactly one is required",
            "重复行的处理：由协调者按 M9 补一条新的决定（新编号，正文含同一上限，"
            f"阿拉伯数字）并把 facts 指向新编号（{REVIEW_DEBT_SOURCE_FIELD}）；"
            "新决定的决策人格（决策人栏的取值）必须以「用户」开头，否则上限留在默认线；"
            "不改写日志" + _LIMIT_USER_QUOTE_NOTE,
            disclosures=disclosures)
    match = matches[0]
    shape = match.get("shape")
    if shape not in ("live5", "legacy11"):
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"decision {source} was found but its row shape {shape!r} "
            "cannot reliably provide the decider and content (canonical "
            "live5/legacy11 shape required)",
            "由协调者按 M9 另记一条新的决定（新编号，规范形状 live5 或 "
            "legacy11，正文含同一上限的完整阿拉伯数字），并把 facts 的来源"
            f"指向新编号（{REVIEW_DEBT_SOURCE_FIELD}）；不改写原记录；"
            "新决定的决策人格必须以「用户」开头，否则上限留在默认线"
            + _LIMIT_USER_QUOTE_NOTE,
            disclosures=disclosures)
    decider = str(match.get("decider") or "").strip()
    # Only a record whose decider cell STARTS with 用户 is a user decision
    # row (FIX-708 R9 follow-up). The three M9 spellings and the ledger's
    # historical forms all start with 用户; a coordinator cell that merely
    # mentions the user (e.g. 协调者（用户经对话裁决委托）) is not one.
    # KI1 item 5 (K5R R-1, 补充 6): the judgment has ONE source —
    # ``goal_bridge.decider_is_user``; the local rule stays only as the
    # pre-K5 fallback (import failure falls back, nothing else does).
    try:
        from goal_bridge import decider_is_user as shared_decider_is_user
    except ImportError:  # pre-K5 bridge: keep the local rule
        shared_decider_is_user = None
    if shared_decider_is_user is not None:
        decider_is_user = bool(shared_decider_is_user(decider))
    else:
        decider_is_user = decider.startswith("用户")
    if not decider_is_user:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"decision {source} decider {decider!r} does not start with 用户 "
            "— a user limit needs a record decided by the user",
            "决策人格必须以「用户」开头；由协调者按 M9 "
            "另记一条新的决定（新编号，决策人格以「用户」开头，正文含同一上限"
            f"的完整阿拉伯数字），并把 facts 的来源指向新编号"
            f"（{REVIEW_DEBT_SOURCE_FIELD}）；不改写原记录；"
            "新决定不满足条件时上限留在默认线"
            + _LIMIT_USER_QUOTE_NOTE,
            disclosures=disclosures)
    text = str(match.get("content") or "")
    token = re.compile(rf"(?<!\d){limit}(?!\d)")
    if token.search(text) is None:
        return _limit_failure(
            REVIEW_DEBT_LIMIT_UNVERIFIED,
            f"decision {source} content does not contain the limit {limit} "
            "as a complete Arabic-digit token (the id/date/other cells do "
            "not count; 100 does not match 1000)",
            "以决定记录为准核对并更正 facts 里的上限"
            f"（{REVIEW_DEBT_LIMIT_FIELD} 与正文都须用阿拉伯数字，正文单元含"
            "同一完整 token）；决定正文确有笔误时由协调者按 M9 另记一条"
            "新决定（新编号，决策人格以「用户」开头，正文含同一上限的完整"
            "阿拉伯数字），不改写原记录；新决定不满足条件时上限留在默认线"
            + _LIMIT_USER_QUOTE_NOTE,
            disclosures=disclosures)
    return _limit_ok(limit, source, disclosures)


class _LimitReadError(Exception):
    def __init__(self, reason_code, reason, remedy):
        super().__init__(reason)
        self.reason_code = reason_code
        self.reason = reason
        self.remedy = remedy


def _limit_ok(limit, source, disclosures):
    return {"ok": True, "limit": limit, "source": source,
            "disclosures": disclosures or []}


# A failed verification never blocks; every remedy therefore describes what
# the workflow does next, not a user action (FIX-708 R9N N-6).
_LIMIT_RETRY_NOTE = ("；本次上限按默认线判定，不因上限阻断；"
                     "下一次准入动作会自动重新核验。")

# KI1 item 10 (RB-N2): the four verification-failure exits name the same
# road — a user's own words, when the record carries them, are copied into
# the new row (decider 「用户（原话）」); without them the workflow does NOT
# open a question for this; the limit stays on the default line.
_LIMIT_USER_QUOTE_NOTE = (
    "；记录里有用户原话时按原话另记（决策人格写「用户（原话）」）；"
    "没有用户原话时不为此发起提问，上限留在默认线，下一次准入自动重新核验")


def _limit_failure(reason_code, reason, remedy, disclosures=None):
    return {"ok": False, "reason_code": reason_code, "reason": reason,
            "remedy": remedy + _LIMIT_RETRY_NOTE,
            "disclosures": disclosures or [],
            "limit": None, "source": None}


def _resolve_governance_dir(governance_dir, repo_root):
    if governance_dir is not None:
        return Path(governance_dir)
    if repo_root is not None:
        return Path(repo_root) / ".governance"
    return Path(".governance")


def _hot_limit_matches(gov_dir, source, timeout_seconds):
    from decision_repository import read_snapshot
    from governance_store import LOCK_DIR_NAME, StoreError

    try:
        snapshot = read_snapshot(gov_dir, timeout_seconds=timeout_seconds)
    except StoreError as exc:
        payload = getattr(exc, "payload", {}) or {}
        code = payload.get("code")
        if code == "lock_contention":
            raise _LimitReadError(
                REVIEW_DEBT_LIMIT_READ_TIMEOUT,
                "decision snapshot lock contention (lock_contention): "
                f"{exc}",
                "锁竞争属可重试类（不是决定无效，不要修改决定记录）") from exc
        if code == "revision_conflict":
            raise _LimitReadError(
                REVIEW_DEBT_LIMIT_READ_TIMEOUT,
                "decision snapshot read hit a mid-read authority switch "
                f"(cause=revision_conflict): {exc}",
                "读快照期间后端切换属可重试类（不是决定无效，"
                "不要修改决定记录）") from exc
        raise _LimitReadError(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"decision snapshot read failed ({code or 'store_error'}): "
            f"{exc}",
            f"检查治理路径与读取权限（{gov_dir}）") from exc
    except (OSError, UnicodeError) as exc:
        raise _LimitReadError(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"decision snapshot unreadable under {gov_dir}: "
            f"{type(exc).__name__}: {exc}",
            f"检查 {gov_dir}/decision-log.md 的路径与读取权限，以及锁目录 "
            f"{gov_dir}/{LOCK_DIR_NAME} 的创建权限") from exc
    records = snapshot.get("records") or []
    return [dict(record, origin="hot", file="decision-log.md")
            for record in records if record.get("id") == source]


def _archive_limit_matches(gov_dir, source):
    from decision_repository import classify_md_document
    from governance_archive_data import GovernanceDataSource

    archive_dir = Path(GovernanceDataSource(gov_dir).archive_decisions_dir)
    matches = []
    disclosures = []
    # R3 note: a missing archive directory simply means there are no archive
    # volumes (a project that never archived); only an existing-but-unreadable
    # path is a read error.
    if not archive_dir.exists():
        return matches, disclosures
    if not archive_dir.is_dir():
        raise _LimitReadError(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"archive decisions path is not a directory: {archive_dir}",
            f"检查 {archive_dir} 的路径与读取权限")
    try:
        volumes = sorted(path for path in archive_dir.glob("*.md")
                         if path.name != ".gitkeep")
    except OSError as exc:
        raise _LimitReadError(
            REVIEW_DEBT_LIMIT_READ_ERROR,
            f"archive decisions directory unreadable ({archive_dir}): "
            f"{type(exc).__name__}: {exc}",
            f"检查 {archive_dir} 的读取权限") from exc
    for volume in volumes:
        try:
            text = volume.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _LimitReadError(
                REVIEW_DEBT_LIMIT_READ_ERROR,
                f"archive decision volume unreadable ({volume}): "
                f"{type(exc).__name__}: {exc}",
                f"检查 {volume} 的路径与读取权限") from exc
        # Archive volumes write rows as reference blocks (`> | ... |`);
        # strip the leading quote marker per line before classification.
        # The classifier strips leading whitespace itself, so `>  |` works.
        normalized = "\n".join(
            re.sub(r"^>\s?", "", line) for line in text.splitlines())
        items = classify_md_document(normalized)
        for item in items:
            if item["kind"] == "record" and item["id"] == source:
                decider, content = _record_decider_content(
                    item.get("shape"), item.get("cells") or [])
                matches.append({
                    "origin": "archive",
                    "file": volume.name,
                    "line": item.get("line_no"),
                    "id": item["id"],
                    "shape": item.get("shape"),
                    "cells": item.get("cells") or [],
                    "decider": decider,
                    "content": content,
                })
            elif item["kind"] == "unresolved":
                # R3 note: unclassifiable table rows never reject the
                # verification — they are disclosed with their line number.
                disclosures.append({"file": volume.name,
                                    "line": item.get("line_no")})
    return matches, disclosures


def _record_decider_content(shape, cells):
    if shape == "live5" and len(cells) > 3:
        return cells[2], cells[3]
    if shape == "legacy11" and len(cells) > 8:
        return cells[8], cells[4]
    return None, None


def _count_consecutive_over_line(record_dir, *, block_size=None):
    """Trailing consecutive over-line admission count (v4a 1.3 caliber).

    Reads ``enforcement-log.jsonl`` backwards in fixed byte blocks.  Splitting
    happens on BYTES first and each line is decoded on its own, so a block
    boundary inside a multi-byte character cannot corrupt the read (R3
    note 1).  Non-admission records are skipped without breaking the run;
    the first admission record that is not an over-line ALLOW/STALE_NOTICE
    (old records without ``review_debt`` included) stops the walk.  Missing
    file -> 0; unreadable/corrupt -> :class:`_EnforcementLogError`.
    """
    if not record_dir:
        return 0
    path = Path(record_dir) / RECORD_FILENAME
    if not path.exists():
        return 0
    size = int(block_size or _STREAK_BLOCK_BYTES)
    if size <= 0:
        raise ValueError("block_size must be positive")
    count = 0
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            pos = handle.tell()
            pending = b""
            while pos > 0:
                start = max(0, pos - size)
                handle.seek(start)
                chunk = handle.read(pos - start)
                pos = start
                data = chunk + pending
                parts = data.split(b"\n")
                pending = parts.pop(0)
                if pos == 0:
                    parts.insert(0, pending)
                    pending = b""
                for raw in reversed(parts):
                    if not raw.strip():
                        continue
                    record = _parse_log_line(path, raw)
                    boundary = record.get("boundary")
                    if boundary not in _ADMISSION_BOUNDARIES:
                        continue
                    decision = record.get("decision")
                    view = record.get("review_debt")
                    if (decision in (DECISION_ALLOW, DECISION_STALE_NOTICE)
                            and isinstance(view, dict)
                            and view.get("over") is True):
                        count += 1
                        continue
                    return count
    except OSError as exc:
        raise _EnforcementLogError(
            f"enforcement log unreadable ({path}): "
            f"{type(exc).__name__}: {exc}") from exc
    return count


def _parse_log_line(path, raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _EnforcementLogError(
            f"enforcement log line is not valid UTF-8 ({path}): {exc}")
    try:
        record = json.loads(text)
    except ValueError as exc:
        raise _EnforcementLogError(
            f"enforcement log JSON is corrupt ({path}): {exc}")
    if not isinstance(record, dict):
        raise _EnforcementLogError(
            f"enforcement log line is not a JSON object ({path})")
    return record


def _attach_over_line_streak(payload, record_dir):
    """Fill review_debt.over_line_streak before the record is written."""
    view = payload.get("review_debt")
    if not isinstance(view, dict):
        return payload
    boundary = payload.get("boundary")
    decision = payload.get("decision")
    if (boundary not in _ADMISSION_BOUNDARIES
            or decision in (DECISION_THROTTLE, DECISION_HARD_BLOCK)
            or view.get("over") is not True):
        view["over_line_streak"] = 0
        return payload
    try:
        view["over_line_streak"] = (
            _count_consecutive_over_line(record_dir) + 1)
    except _EnforcementLogError as exc:
        view["over_line_streak"] = None
        payload["record_error"] = str(exc)
    return payload


def _attach_limit_verification(payload, result):
    """Carry a failed limit verification into the decision output (FIX-708 R9).

    A verification failure no longer hard-blocks: the decision is made on the
    default disclosure line and this receipt keeps the reason and the way out
    visible. ``decide`` calls this helper for both its normal and fail-closed
    returns; the CLI entry no longer calls it (FIX-708 RNB3 N-3). The
    disclosures list is written once by the caller (FIX-708 R9N N-8).
    """
    payload["review_debt_limit_verification"] = "unverified"
    payload["review_debt_limit_reason_code"] = result["reason_code"]
    payload["review_debt_limit_reason"] = result["reason"]
    payload["review_debt_limit_remedy"] = result["remedy"]
    return payload


def cmd_enforcement_check(args, governance_dir=None, repo_root=None):
    """CLI entry — returns the family exit code (0/2/3/4).

    Exit 0 ALLOW / 2 HARD_BLOCK (incl. fail-closed + invalid switch) /
    3 THROTTLE / 4 STALE_NOTICE (non-blocking rebuild notice).
    Switch off (GOVERNANCE_ENFORCEMENT=off) = advisory baseline: exit 0,
    zero records, zero side effects — behavior identical to a world
    without this face (zero drift).
    """
    if getattr(args, "print_strategy", False):
        print(json.dumps(_strategy_public(), ensure_ascii=False))
        return EXIT_ALLOW

    record_dir = (getattr(args, "record_dir", None)
                  or (str(governance_dir) if governance_dir else None))

    state = switch_state(os.environ.get(
        getattr(args, "switch_env", None) or ENFORCEMENT_SWITCH_ENV))
    if state is None:
        value = os.environ.get(ENFORCEMENT_SWITCH_ENV)
        payload = {
            "decision": DECISION_HARD_BLOCK,
            "boundary": None,
            "channel": None,
            "task_id": None,
            "actor": None,
            "reason_code": "enforcement-switch-invalid",
            "reason": f"invalid {ENFORCEMENT_SWITCH_ENV}={value!r} — "
                      "fail-closed conservative block (非法值不猜)",
            "remedy": f"set {ENFORCEMENT_SWITCH_ENV} to on/off or unset it",
            # No user limit can take effect under an invalid switch.
            "limit_applicable": False,
            "debt_points": None,
            "stale_surfaces": [],
            "mode": _MODE_ENFORCED,
        }
        _emit(payload, record_dir)
        return EXIT_HARD_BLOCK

    facts_path = getattr(args, "facts", None)
    if state == "off":
        # 零漂移：不读 facts、不判定、不落记录——advisory 基线行为。
        payload = {
            "decision": DECISION_ALLOW,
            "boundary": None,
            "channel": None,
            "task_id": None,
            "actor": None,
            "reason_code": "enforcement-disabled",
            "reason": f"{ENFORCEMENT_SWITCH_ENV}=off — advisory baseline "
                      "(zero enforcement side effects)",
            "remedy": "unset the switch (or set on) to re-enable layered "
                      "enforcement",
            # Advisory baseline: no user limit takes effect.
            "limit_applicable": False,
            "debt_points": None,
            "stale_surfaces": [],
            "mode": _MODE_ADVISORY,
        }
        print(json.dumps(payload, ensure_ascii=False))
        print(f"[{RECORD_ANCHOR}] decision=ALLOW mode={_MODE_ADVISORY} "
              f"({ENFORCEMENT_SWITCH_ENV}=off)", file=sys.stderr)
        return EXIT_ALLOW

    if not facts_path:
        print(json.dumps({
            "decision": DECISION_HARD_BLOCK,
            "reason_code": "enforcement-fail-closed",
            "reason": "--facts <path> is required unless --print-strategy",
            "remedy": "pass --facts with the boundary-action facts JSON",
            # Without facts no user limit was verified or applied.
            "limit_applicable": False,
            "mode": _MODE_ENFORCED,
        }))
        return EXIT_HARD_BLOCK

    try:
        with open(facts_path, "r", encoding="utf-8") as handle:
            facts = json.load(handle)
    except Exception as exc:
        payload = decide(None)  # fail-closed 模板
        payload["reason"] = (
            f"facts file unreadable ({facts_path}): "
            f"{type(exc).__name__}: {exc} — conservative block "
            "(fail-closed)")
        payload["facts_path"] = str(facts_path)
        _emit(payload, record_dir)
        return EXIT_HARD_BLOCK

    # 用户上限在 decide 之前由命令行核对决定记录（纯判定器不读台账）。
    # DEC-609 第 (1)(2) 项：适用面由策略表单一判定（_limit_applies_to）——
    # 该边界行带 review-debt 限流、非白名单通道、且不是表里的 WIP 豁免
    # 边界时才读台账；其余动作不核验，按默认线判定。已声明但不适用的
    # 字段不静默丢弃：决定输出带 limit_fields_disclosure。
    limit_applicable = _limit_applies_to(facts)
    verification = _limit_ok(None, None, [])
    unverified = None
    if limit_applicable:
        verification = _verify_user_limit(
            facts, governance_dir=governance_dir, repo_root=repo_root)
    if not verification["ok"]:
        # FIX-708 R9 (design §7): a failed verification does not hard-block.
        # Keep the failure receipt, continue on the default disclosure line
        # with verified_user_limit=None, and retry verification on the next
        # admission (no failure cache).
        unverified = verification
        verification = _limit_ok(None, None,
                                 verification.get("disclosures") or [])

    ignored_fields = None if limit_applicable else \
        _limit_fields_disclosure(facts)
    payload = decide(facts, verified_user_limit=verification["limit"],
                     limit_verification_unverified=unverified)
    # decide() attaches the four unverified disclosure keys itself (R9N
    # review N-6); the CLI only writes the disclosures list below, once.
    if ignored_fields:
        payload["limit_fields_disclosure"] = ignored_fields
    # One write for both the verified path's archive disclosures and the
    # unverified failure receipt (FIX-708 R9N N-8); an unverified decision
    # always carries the field so its output shape stays stable (N-10).
    disclosures = verification.get("disclosures") or []
    if disclosures or unverified is not None:
        payload["review_debt_limit_disclosures"] = disclosures
    payload = _attach_over_line_streak(payload, record_dir)
    payload = _emit(payload, record_dir)
    return _EXIT_BY_DECISION.get(payload["decision"], EXIT_HARD_BLOCK)


def add_enforcement_check_arguments(parser):
    parser.add_argument(
        "--facts", default=None,
        help="Path to the boundary-action facts JSON (boundary/action/"
             "state projection of the check outputs). When the user set a "
             "project review-debt limit, state carries "
             "review_debt_budget_user_limit + review_debt_budget_source "
             "(DEC-<number>) on admission actions")
    parser.add_argument(
        "--record-dir", default=None,
        help="Directory for the enforcement-log.jsonl machine record "
             "(default: the engine-resolved governance dir)")
    parser.add_argument(
        "--print-strategy", action="store_true",
        help="Print the strategy table (six boundaries × three layers) "
             "as grep-able JSON and exit 0")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="enforcement",
        description="FEAT-095 action-level enforcement (six boundaries, "
                    "three layers; protocol+CLI face — no host-level "
                    "interception claim)")
    sub = parser.add_subparsers(dest="command")
    face = sub.add_parser("enforcement-check")
    add_enforcement_check_arguments(face)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return cmd_enforcement_check(args)


if __name__ == "__main__":
    sys.exit(main())
