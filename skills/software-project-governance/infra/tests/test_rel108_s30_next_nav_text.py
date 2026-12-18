"""Operator contracts for next-step navigation at a quiescent point (REL-108 S30)."""

import unittest
from pathlib import Path

if __package__:
    from . import test_rel108_s13a_escalation_lists as protocol
else:  # unittest discovery also loads this file as a top-level module.
    import test_rel108_s13a_escalation_lists as protocol


class NextNavigationTextTests(unittest.TestCase):
    def test_navigation_when_work_settles(self):
        lines = protocol._read(protocol._BEHAVIOR)
        body = protocol._unfenced(protocol._find_section(lines, "下一步导航（静止点交互）", 3))
        settled = protocol._unique_line(body, "**静止点**")
        self.assertIn("本 session 的既有事务全部收尾或被阻断", settled)
        self.assertIn("会话开始、尚未受理任何事务时不算", settled)
        self.assertIn("静止点未到的收口只写机器快照", settled)

        candidates = protocol._unique_line(body, "**候选**")
        self.assertIn("推进类还有可继续的项时，演进类只进导航快照", candidates)
        self.assertIn("每项候选按关键行为契约第 5 条标注类别与需求源", candidates)
        self.assertIn("收工不是失败态，交接件是 M4.2 的会话快照", candidates)

        notice = protocol._unique_line(body, "**呈现与确认**")
        for phrase in ("每处静止点 MUST 发一条导航简报", "同一时刻只发这一份",
                       "静止点的确认与 M5.6 第 5 条的重问只作编排指引",
                       "interruption_budget 三问之和"):
            self.assertIn(phrase, notice)
        # FIX-708 R1/R2 (§3.1; DEC-639/P11): default-confirm 不再无条件确认下一步。
        confirm = protocol._unique_line(body, "- **default-confirm**")
        self.assertIn("下一步在已确认的计划与授权内就直接做并通知", confirm)
        self.assertIn("只有下一步需要新授权", confirm)
        self.assertIn("无真选择时不发问", confirm)
        self.assertIn("确认无应答按 M5.6 处置", confirm)
        autonomous = protocol._unique_line(body, "- **maximum-autonomy")
        for phrase in ("没有真选择时不提问", "有真选择时提问并等答复", "建议收工时不提问"):
            self.assertIn(phrase, autonomous)
        authorization = protocol._unique_line(body, "需要新授权的候选")
        self.assertIn("任何模式下都不得默认执行", authorization)

    def test_contract_and_decision_tables_reflect_the_two_modes(self):
        skill = protocol._find_section(protocol._read(protocol._SKILL), "关键行为契约（MUST", 3)
        detail_path = protocol._BEHAVIOR.with_name("behavior-contract-details.md")
        detail = protocol._find_section(protocol._read(detail_path), "C2", 3)
        for source in (skill, detail):
            contract = protocol._unique_line(source, "2. **完成必推荐")
            self.assertIn("task-priority-analysis --evidence-task", contract)
            self.assertIn("fail-closed", contract)
            # FIX-708 R2 (§3.4; DEC-639/P11): 已授权的下一步直接做并通知；
            # 只有需要新授权才问，不再按 default-confirm/maximum-autonomy 分叉。
            self.assertTrue(
                "需要新授权才问" in contract
                or ("需要新授权" in contract and "才按 B3 问" in contract),
                contract)
            self.assertNotIn("default-confirm 下用 AskUserQuestion 确认下一步", contract)
            self.assertNotIn("maximum-autonomy 下有真选择才问", contract)
            self.assertIn("三要素推荐卡", contract)
        boundary = protocol._read(protocol._BOUNDARY)
        for row_name in ("| 任务排序 | 已确认方向的下一步做什么 |", '| 任务完成后停下来问"接下来做什么"'):
            row = protocol._unique_line(boundary, row_name)
            self.assertIn("需要新授权", row)
            self.assertNotIn("default-confirm 下用 AskUserQuestion 确认", row)
            self.assertNotIn("maximum-autonomy 下有真选择才问", row)

    def test_coordinator_owns_navigation_within_the_session(self):
        evolution = Path(__file__).resolve().parents[4] / "docs/governance/evolution.md"
        transaction = protocol._find_section(protocol._read(evolution), "一笔事务怎样推进", 2)
        row = protocol._unique_line(transaction, "| 路径规划、落盘契约 |")
        self.assertIn("会话内由协调者在既有事务全部收尾或被阻断的静止点做下一步导航", row)
        self.assertIn("宿主提供权限、隔离和执行能力", row)
