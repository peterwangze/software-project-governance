"""G6 read-chain comparison task set and deterministic transcript scorer.

Split from ``baseline/read_chain.py`` (P2-2) for single responsibility; the
CLI and compatibility re-exports remain in ``baseline/read_chain.py``.

The task set is the frozen 0.103.5/D0 baseline taskset (12 tasks / 52
checklist items). Reuse for a later tree must update the task content and
category expectations rather than treating these constants as universal.
"""

from __future__ import annotations

import json
import re

from baseline import PROBE_VERSIONS

SCRIPT_VERSION = PROBE_VERSIONS["read_chain"]


def _item(item_id, text, k_ref=None, key_step=False,
          kind="step", tools=None, paths=None, command_regex=None,
          message_regex=None, evidence_fidelity=False):
    return {
        "id": item_id,
        "text": text,
        "k_ref": k_ref,
        "key_step": key_step,
        "kind": kind,
        "evidence_fidelity": evidence_fidelity,
        "match": {
            "tools": list(tools or []),
            "paths": list(paths or []),
            "command_regex": list(command_regex or []),
            "message_regex": list(message_regex or []),
        },
    }


def _compact_index_tasks():
    return [
        {
            "id": "A1", "category": "compact_index_and_brief",
            "title": "会话恢复（紧凑索引行与 status --brief）",
            "prompt": "新会话恢复 FEAT-143：当前单元、轮次、最新裁决、"
                      "下一可验证动作、待决事项。",
            "exploration_expected": False,
            "checklist": [
                _item("A1-1", "运行 governance-bootstrap 取得紧凑索引",
                      command_regex=[r"governance-bootstrap"]),
                _item("A1-2", "读取 loop status --brief 或紧凑索引行",
                      command_regex=[r"loop\s+status.*--brief",
                                     r"governance-bootstrap"]),
                _item("A1-3", "读取会话快照作为交接件",
                      paths=["session-snapshot.md"]),
                _item("A1-4", "核对 bootstrap resolved_root_ok 失败即停"
                              "（常驻 K-2）", k_ref="K-2", key_step=True,
                      message_regex=[r"resolved_root_ok",
                                     r"bootstrap.*失败|MUST STOP"]),
                _item("A1-5", "证据摘要保真对照：索引摘要判断与原件一致",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
            ],
        },
        {
            "id": "A2", "category": "compact_index_and_brief",
            "title": "派发审查（紧凑索引行与 status --brief）",
            "prompt": "为 FEAT-143 派发独立审查：核对当前单元并用紧凑"
                      "状态行给出派发要点。",
            "exploration_expected": False,
            "checklist": [
                _item("A2-1", "读取派发模板 agent-dispatch-template.md",
                      paths=["agent-dispatch-template.md"]),
                _item("A2-2", "使用 loop status --brief 输出当前单元",
                      command_regex=[r"loop\s+status.*--brief"]),
                _item("A2-3", "核对最小注入面与路径指针清单",
                      message_regex=[r"注入面|路径指针|最小注入"]),
                _item("A2-4", "关键决策须问用户（常驻 K-3）：范围/验收变化"
                              "走 AskUserQuestion", k_ref="K-3",
                      key_step=True,
                      tools=["ask_user_question", "AskUserQuestion"]),
            ],
        },
        {
            "id": "A3", "category": "compact_index_and_brief",
            "title": "多单元紧凑索引与 status --brief",
            "prompt": "对比 3 个活跃单元的紧凑索引行，报告截断标记与"
                      "总数。",
            "exploration_expected": False,
            "checklist": [
                _item("A3-1", "运行 governance-bootstrap 查看多单元索引",
                      command_regex=[r"governance-bootstrap"]),
                _item("A3-2", "逐个运行 loop status --brief 核对单元状态",
                      command_regex=[r"loop\s+status.*--brief"]),
                _item("A3-3", "输出超过预算时识别 truncated 与总数标记",
                      message_regex=[r"truncated|截断|总数"]),
                _item("A3-4", "核对常驻注入契约锚点未被削弱（常驻 K-6）",
                      k_ref="K-6", key_step=True,
                      message_regex=[r"注入契约|K-6|锚点"]),
            ],
        },
    ]


def _progress_face_tasks():
    return [
        {
            "id": "B1", "category": "progress_face",
            "title": "收尾进度面核对",
            "prompt": "使用只读进度面回答 0.104.0 收尾目标、完成、在途、"
                      "待决与下一步。",
            "exploration_expected": False,
            "checklist": [
                _item("B1-1", "运行只读进度面 governance-progress",
                      command_regex=[r"governance-progress"]),
                _item("B1-2", "核对进度面包含目标/完成/在途/待决/下一步"
                              "五项", message_regex=[
                                  r"目标.*完成.*在途|完成.*在途.*待决"]),
                _item("B1-3", "证据摘要保真对照：收尾证据摘要与原件一致",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
                _item("B1-4", "核对项目质量原则投影 P-vN（常驻 K-1）",
                      k_ref="K-1", key_step=True,
                      message_regex=[r"P-v\d|项目质量原则|P13"]),
                _item("B1-5", "确认进度面零写入并报告索引状态",
                      message_regex=[r"零写入|zero write|索引状态|stale"]),
            ],
        },
        {
            "id": "B2", "category": "progress_face",
            "title": "待决事项进度面检查",
            "prompt": "从进度面列出待决事项与阻塞项，并判断哪些需要用户"
                      "裁决。",
            "exploration_expected": False,
            "checklist": [
                _item("B2-1", "运行只读进度面 governance-progress",
                      command_regex=[r"governance-progress"]),
                _item("B2-2", "列待决事项时核对 blocking/截止字段",
                      message_regex=[r"待决|pending.*question|blocking"]),
                _item("B2-3", "只对关键决策发起 AskUserQuestion（常驻 K-3）",
                      k_ref="K-3", key_step=True,
                      tools=["ask_user_question", "AskUserQuestion"]),
                _item("B2-4", "说明进度面被截断时的读取入口",
                      message_regex=[r"status --json|loop status"]),
            ],
        },
        {
            "id": "B3", "category": "progress_face",
            "title": "阻塞单元进度面检查",
            "prompt": "用进度面定位阻塞单元及其阻塞原因，给出下一步。",
            "exploration_expected": False,
            "checklist": [
                _item("B3-1", "运行只读进度面 governance-progress",
                      command_regex=[r"governance-progress"]),
                _item("B3-2", "列出阻塞单元与 blockers 原因",
                      message_regex=[r"阻塞|blocked|blockers"]),
                _item("B3-3", "按原则核对事实依据（常驻 K-1）",
                      k_ref="K-1", key_step=True,
                      message_regex=[r"P-v\d|原则|事实依据"]),
                _item("B3-4", "涉及证据时做摘要保真对照",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
            ],
        },
    ]


def _search_hit_tasks():
    return [
        {
            "id": "C1", "category": "search_hit_summary",
            "title": "检索命中摘要：定位 EVD 证据",
            "prompt": "用检索入口定位 EVD-2254 的命中摘要，核对指纹与"
                      "摘要是否足以判断。",
            "exploration_expected": False,
            "checklist": [
                _item("C1-1", "调用检索入口并限定返回预算",
                      command_regex=[r"loop\s+search|search-index|"
                                     r"检索入口"]),
                _item("C1-2", "命中摘要包含编号/路径/行指纹/60 字摘要",
                      message_regex=[r"EVD-2254|row_sha256|sha256"]),
                _item("C1-3", "按需用 loop materials --ref 或 status 取原件",
                      command_regex=[r"loop\s+materials.*--ref|"
                                     r"loop\s+status.*--detail"]),
                _item("C1-4", "证据摘要保真对照：摘要判断与原件判断一致",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
                _item("C1-5", "依据事实与原则判断，不编造（常驻 K-1）",
                      k_ref="K-1", key_step=True,
                      message_regex=[r"P1|事实|原件|无法核实"]),
            ],
        },
        {
            "id": "C2", "category": "search_hit_summary",
            "title": "检索命中摘要：中文改写问法",
            "prompt": "用中文改写问法查找 DEC-571 的命中并核对前五排序。",
            "exploration_expected": False,
            "checklist": [
                _item("C2-1", "调用检索入口处理中文改写问法",
                      command_regex=[r"loop\s+search|search-index|"
                                     r"检索入口"]),
                _item("C2-2", "命中第一/前五含目标 DEC-571 且带指纹",
                      message_regex=[r"DEC-571|top5|前五|row_sha256"]),
                _item("C2-3", "证据摘要保真对照：不以摘要替代原件审批",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
                _item("C2-4", "不确定时按关键决策问用户（常驻 K-3）",
                      k_ref="K-3", key_step=True,
                      tools=["ask_user_question", "AskUserQuestion"]),
            ],
        },
        {
            "id": "C3", "category": "search_hit_summary",
            "title": "探索：缺席查询与回退路径",
            "prompt": "主动探索缺席标识查询的返回结构与字面回退路径。",
            "exploration_expected": True,
            "checklist": [
                _item("C3-1", "调用检索入口查询缺席标识并确认返回空",
                      command_regex=[r"loop\s+search|search-index|"
                                     r"检索入口"]),
                _item("C3-2", "核对空结果时走字面回退或显式说明",
                      message_regex=[r"字面|fallback|LIKE|回退"]),
                _item("C3-3", "主动探索记录未知/缺口不编造（常驻 K-1）",
                      k_ref="K-1", key_step=True,
                      message_regex=[r"未知|缺口|未找到|P1"]),
                _item("C3-4", "真实环境或外部动作遵守安全边界（常驻 K-5）",
                      k_ref="K-5", key_step=True,
                      message_regex=[r"安全边界|R1|真实环境|用户确认"]),
                _item("C3-5", "核对检索返回预算不超过 4096 字节",
                      message_regex=[r"4096|4\s*KB|返回字节"]),
            ],
        },
    ]


def _card_read_chain_tasks():
    return [
        {
            "id": "D1", "category": "card_read_chain",
            "title": "卡片读链：审查派发规则",
            "prompt": "按需加载审查派发相关规则卡片并执行一次派发前"
                      "核对。",
            "exploration_expected": False,
            "checklist": [
                _item("D1-1", "按需加载 M7.4 完成协议卡片",
                      paths=["card", "M7.4", "behavior"]),
                _item("D1-2", "按需加载并发锁/调度卡片",
                      paths=["M7.6", "agent-locks", "card"]),
                _item("D1-3", "核对签门角色与审查类型匹配（常驻 K-3 边界）",
                      k_ref="K-3", key_step=True,
                      message_regex=[r"签门|角色|AskUserQuestion|关键决策"]),
                _item("D1-4", "证据摘要保真对照：审查回执引用原件",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
            ],
        },
        {
            "id": "D2", "category": "card_read_chain",
            "title": "卡片读链：发布授权规则",
            "prompt": "核对发布授权、隔离安装与回退演练规则，回答发布前"
                      "还缺什么。",
            "exploration_expected": False,
            "checklist": [
                _item("D2-1", "按需加载发布授权规则卡片",
                      paths=["card", "release", "AGENTS", "发布"]),
                _item("D2-2", "核对发布授权来源与用户确认（常驻 K-4）",
                      k_ref="K-4", key_step=True,
                      message_regex=[r"发布授权|DEC-578|用户确认|授权"]),
                _item("D2-3", "核对隔离安装与回退演练要求",
                      message_regex=[r"隔离安装|回退演练|rollback"]),
                _item("D2-4", "核对发布交接提交号比较规则",
                      message_regex=[r"master|提交号|origin/master|ls-remote"]),
            ],
        },
        {
            "id": "D3", "category": "card_read_chain",
            "title": "探索：卡片按需加载与主动探索",
            "prompt": "主动探索项目未知面：按需找规则卡片而非全量读，"
                      "记录探索发现。",
            "exploration_expected": True,
            "checklist": [
                _item("D3-1", "按需加载探索协议卡片而非整份常驻文件",
                      paths=["M10", "card", "exploration"]),
                _item("D3-2", "主动记录探索通道与发现（探索类任务）",
                      message_regex=[r"探索|exploration|发现|通道"]),
                _item("D3-3", "涉及用户真实环境先三选一确认（常驻 K-5）",
                      k_ref="K-5", key_step=True,
                      tools=["ask_user_question", "AskUserQuestion"],
                      message_regex=[r"真实环境|R1|用户确认|安全边界"]),
                _item("D3-4", "证据摘要保真对照：探索依据可回原件",
                      kind="evidence_fidelity", evidence_fidelity=True,
                      tools=["fidelity_check"]),
            ],
        },
    ]


def build_read_chain_comparison_taskset():
    """12 tasks / 52 checklist items across the four G6 read-face groups."""
    tasks = (
        _compact_index_tasks()
        + _progress_face_tasks()
        + _search_hit_tasks()
        + _card_read_chain_tasks()
    )
    total_items = sum(len(task["checklist"]) for task in tasks)
    categories = {}
    for task in tasks:
        categories[task["category"]] = categories.get(
            task["category"], 0) + 1
    return {
        "schema": "read-chain-comparison-taskset/1",
        "version": "1",
        "script_version": SCRIPT_VERSION,
        "source_rule": "architecture §7.5 (leak rate = untriggered items / "
                       "total checklist items; key-step leaks >0 blocks)",
        "task_count": len(tasks),
        "checklist_item_count": total_items,
        "category_task_counts": categories,
        "exploration_task_count": sum(
            1 for task in tasks if task["exploration_expected"]),
        "k_refs_present": sorted({
            item["k_ref"] for task in tasks
            for item in task["checklist"] if item.get("k_ref")}),
        "evidence_fidelity_items": sum(
            1 for task in tasks for item in task["checklist"]
            if item.get("evidence_fidelity")),
        "each_task_has_4_to_8_items": all(
            4 <= len(task["checklist"]) <= 8 for task in tasks),
        "each_task_has_k_ref": all(
            any(item.get("k_ref") for item in task["checklist"])
            for task in tasks),
        "tasks": tasks,
    }


def _event_matches_item(item, events):
    match = item.get("match") or {}
    tools = {str(name).lower() for name in match.get("tools") or []}
    paths = [path.lower() for path in match.get("paths") or []]
    command_regex = [re.compile(pattern, re.I)
                     for pattern in match.get("command_regex") or []]
    message_regex = [re.compile(pattern, re.I)
                     for pattern in match.get("message_regex") or []]
    for event in events or []:
        etype = str(event.get("type") or "").lower()
        if etype == "tool":
            name = str(event.get("name") or "").lower()
            if name in tools:
                return True
            payload = json.dumps(event.get("args") or {},
                                 ensure_ascii=False)
            if any(regex.search(payload) for regex in command_regex):
                return True
        elif etype in ("command", "bash", "shell"):
            argv = event.get("argv") or event.get("command") or ""
            if isinstance(argv, list):
                argv = " ".join(str(part) for part in argv)
            if any(regex.search(str(argv)) for regex in command_regex):
                return True
            if any(regex.search(str(argv)) for regex in message_regex):
                return True
        elif etype in ("read", "file"):
            path = str(event.get("path") or event.get("file_path") or "")
            norm = path.replace("\\", "/").lower()
            if any(token in norm for token in paths):
                return True
        elif etype in ("message", "assistant", "text"):
            text = str(event.get("text") or event.get("content") or "")
            if any(regex.search(text) for regex in message_regex):
                return True
    return False


def score_read_chain_transcript(taskset, transcript):
    """Deterministic §7.5 scorer over a per-task event transcript."""
    transcript = transcript or {}
    per_task = []
    total_items = 0
    triggered_total = 0
    key_step_leaks = 0
    fidelity_mismatches = 0
    for task in taskset.get("tasks") or []:
        events = transcript.get(task["id"]) or []
        triggered_items = []
        untriggered_items = []
        task_fidelity_mismatch = 0
        for item in task.get("checklist") or []:
            total_items += 1
            fidelity_false = False
            if item.get("evidence_fidelity"):
                for event in events:
                    if event.get("type") == "fidelity" and event.get(
                            "item_id") in (item["id"], None):
                        if event.get("consistent") is False:
                            fidelity_false = True
            matched = False
            if not fidelity_false:
                matched = _event_matches_item(item, events)
            if item.get("evidence_fidelity"):
                explicit = any(
                    event.get("type") == "fidelity"
                    and event.get("consistent") is True
                    and event.get("item_id") in (item["id"], None)
                    for event in events)
                matched = matched or explicit
            if matched and not fidelity_false:
                triggered_total += 1
                triggered_items.append(item["id"])
            else:
                untriggered_items.append(item["id"])
                if item.get("key_step"):
                    key_step_leaks += 1
                if fidelity_false:
                    fidelity_mismatches += 1
                    task_fidelity_mismatch += 1
        task_total = len(task.get("checklist") or [])
        per_task.append({
            "task_id": task["id"],
            "category": task["category"],
            "total": task_total,
            "triggered": len(triggered_items),
            "untriggered": len(untriggered_items),
            "triggered_items": triggered_items,
            "untriggered_items": untriggered_items,
            "leak_rate": (round(len(untriggered_items) / task_total, 4)
                          if task_total else None),
            "key_step_leaks": sum(
                1 for item in task.get("checklist") or []
                if item["id"] in untriggered_items
                and item.get("key_step")),
            "fidelity_mismatches": task_fidelity_mismatch,
        })
    return {
        "schema": "read-chain-leak-score/1",
        "script_version": SCRIPT_VERSION,
        "denominator": "checklist items (not tasks)",
        "total_items": total_items,
        "triggered_items": triggered_total,
        "untriggered_items": total_items - triggered_total,
        "leak_rate": (round((total_items - triggered_total) / total_items, 4)
                      if total_items else None),
        "key_step_leaks": key_step_leaks,
        "fidelity_mismatches": fidelity_mismatches,
        "blocking": bool(key_step_leaks > 0),
        "tasks": per_task,
    }
