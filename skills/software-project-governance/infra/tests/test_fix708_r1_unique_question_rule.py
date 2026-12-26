"""FIX-708 R1 — one authoritative "when to ask the user" rule, copies removed.

Basis: design redo-rules.r0.md §1 and §2 items 1-11, 14-20, 25-31/32/36-39;
DEC-638/DEC-639/DEC-640 (a repeat question with no new information is noise,
a limit that always gets "continue" has no discrimination, and a review step
that exists only to ask is a blocker) and principle P11 (old tests are not
authority when they encode superseded assumptions).

The guard is intentionally textual: R1 is a rules-and-copies change, so the
only observable is which text remains and where it points.
"""

import re
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
SKILL = ROOT / "skills/software-project-governance/SKILL.md"
PROTOCOL = ROOT / "skills/software-project-governance/references/behavior-protocol.md"
BOUNDARY = ROOT / "skills/software-project-governance/references/interaction-boundary.md"
FAILURES = ROOT / "skills/software-project-governance/references/agent-failure-modes.md"
ROUTER = ROOT / "commands/governance.md"
INIT = ROOT / "commands/governance-init.md"
REVIEW = ROOT / "commands/governance-review.md"
TOOLS = ROOT / "skills/software-project-governance/infra/TOOLS.md"
AGENTS = ROOT / "AGENTS.md"
PERSONA = ROOT / "agent-presets/governance/persona.md.template"
DSH = ROOT / "adapters/dsh/AGENTS.md.template"


def read(path):
    return path.read_text(encoding="utf-8")


def section(text, heading):
    match = re.search(r"^(#{1,6}) " + re.escape(heading) + r"[^\n]*$", text, re.M)
    if not match:
        raise AssertionError(f"Missing section {heading}")
    remainder = text[match.end():]
    return re.split(r"^#{1," + str(len(match.group(1))) + r"} ", remainder, maxsplit=1, flags=re.M)[0]


class UniqueRuleTests(unittest.TestCase):
    def test_b3_is_the_single_body(self):
        b3 = section(read(SKILL), "B3 何时问用户")
        for phrase in ("默认不停、不问", "问之前依次过三关，任何一关不过就不问",
                       "只有用户能给", "已有裁决或授权覆盖", "这一问带新信息、需要新判断",
                       "一次问清，可合并的合并", "识别出来就问，不等静止点"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, b3)

    def test_skill_entry_sentences_point_at_b3(self):
        skill = read(SKILL)
        self.assertIn("用户交互只在过 B3 三关后发生；已授权即可逆的推进直接做", skill)
        self.assertIn("是否存在过 B3 三关后仍需用户裁决的事项", skill)
        self.assertIn("静止点只写导航快照并通知；需要新授权时才问", skill)
        self.assertIn("default-confirm 下下一步在已确认计划与授权内就直接做并通知", skill)

    def test_m52_and_m53_no_longer_restate_the_criteria(self):
        protocol = read(PROTOCOL)
        m52 = section(protocol, "M5.2 ")
        self.assertIn("触发判定按 SKILL.md B3", m52)
        self.assertNotIn("| 需要用户决定的事项 |", m52)
        m53 = section(protocol, "M5.3 ")
        self.assertIn("B3 三关", m53)
        self.assertNotIn("**关键决策**", m53)
        self.assertNotIn("**非关键决策**", m53)
        self.assertNotIn("**判断标准**", m53)
        self.assertIn("**技术判断不是关键决策**", m53)
        self.assertIn("**升级时的表达**", m53)

    def test_question_sheet_keeps_shape_and_machine_check_only(self):
        m53 = section(read(PROTOCOL), "M5.3 ")
        sheet = [line for line in m53.splitlines() if line.startswith("**提问单**")][0]
        self.assertIn("是否需要问由 B3 三关判定", sheet)
        self.assertIn("机检只核对结构、说明、推荐项与术语", sheet)
        self.assertIn("不再设人工措辞复核", sheet)
        # FIX-690 K6 (DEC-592(1)/DEC-638, P11): F-02 was deleted with the
        # escalation chain, so the fixed-shape table is seven, not eight; the
        # old "八种" expectation encoded the retired shape.
        self.assertIn("七种", sheet)
        self.assertNotIn("Design Reviewer 复核", sheet)
        self.assertNotIn("复核要求跟事项走", sheet)
        self.assertNotIn("等不到复核人", sheet)
        self.assertNotIn("1 至 3 问", sheet)

    def test_m54_is_gone_and_m54b_keeps_the_guard(self):
        protocol = read(PROTOCOL)
        self.assertNotIn("### M5.4 何时跳过 AskUserQuestion", protocol)
        m54b = section(protocol, "M5.4b ")
        self.assertIn("不是纯通知，不得把决策包装成通知", m54b)
        self.assertNotIn("不得援引 M5.4", m54b)

    def test_m55_first_question_trigger_points_at_b3(self):
        m55 = section(read(PROTOCOL), "M5.5 ")
        self.assertIn("按 B3 三关；过三关的事项识别出来就问，不要求下一工具动作即问", m55)

    def test_m58_default_confirm_does_not_ask_when_authorized(self):
        m58 = section(read(PROTOCOL), "M5.8 ")
        self.assertIn("下一步在已确认的计划与授权内就直接做并通知", m58)
        self.assertIn("只有下一步需要新授权", m58)
        self.assertIn("无真选择时不发问", m58)
        self.assertIn("识别出来就问；非阻断的攒批以小时计、不过夜", m58)


class BoundaryCopiesTests(unittest.TestCase):
    def test_judgment_and_trigger_tables_are_pointers(self):
        boundary = read(BOUNDARY)
        principles = section(boundary, "判定原则")
        self.assertIn("判定按 SKILL.md B3", principles)
        self.assertNotIn("1. 需要表达**意图或偏好**", principles)
        triggers = section(boundary, "Critical Triggers")
        self.assertIn("并入 SKILL.md B3 三关", triggers)
        self.assertNotIn("满足任一条件时 MUST 使用 AskUserQuestion", triggers)

    def test_type_b_and_c_tables_are_gone(self):
        boundary = read(BOUNDARY)
        type_b = section(boundary, "类型 B：需用户输入")
        self.assertIn("按 SKILL.md B3 三关判定", type_b)
        self.assertNotIn("| 活动类型 | 示例 | 交互方式 |", type_b)
        type_c = section(boundary, "类型 C：需用户确认")
        self.assertIn("按 SKILL.md B3 三关判定", type_c)
        self.assertNotIn("| 活动类型 | 示例 | 交互方式 |", type_c)

    def test_key_decision_table_and_dri_table_are_gone(self):
        boundary = read(BOUNDARY)
        key = section(boundary, "关键决策分类")
        self.assertIn("按 SKILL.md B3 三关判定", key)
        self.assertNotIn("| 决策类型 | 触发条件 | 交互方式 |", key)
        dri = section(boundary, "DRI 决策权限定义")
        self.assertIn("先按 SKILL.md B3 三关判定", dri)
        self.assertNotIn("| 维度 | DRI 有权决定 | 需 Escalation 决定 |", dri)

    def test_interruption_budget_is_guidance_only(self):
        budget = section(read(BOUNDARY), "interruption_budget")
        self.assertIn("一次合计不超过三问只作编排指引，不作推迟发问的理由", budget)
        self.assertIn("不得用「要不要继续」打断已授权执行链", budget)
        self.assertNotIn("每个工作单元最多打断用户一次", budget)

    def test_anti_interrupt_and_sorting_rows_continue_authorized_work(self):
        boundary = read(BOUNDARY)
        self.assertIn("任务完成后直接继续已授权的下一项并通知", boundary)
        self.assertIn("在已确认方向与授权内直接执行下一项并通知；只有需要新授权才问", boundary)


class FailureModeTests(unittest.TestCase):
    def test_closing_does_not_ask_for_priority(self):
        self.assertIn("收工只发状态摘要；下次优先级在已确认计划与授权内直接继续",
                      read(FAILURES))

    def test_failure_mode_11_covers_both_error_directions(self):
        mode = section(read(FAILURES), "失败模式 11")
        self.assertIn("该问而没问", mode)
        self.assertIn("把工作流能解决的事丢给用户", mode)
        self.assertIn("交付审查只对用户看得见、用得上的成品", mode)
        self.assertIn("成品:可见——", mode)
        self.assertNotIn("默认是问，跳过是例外", mode)
        self.assertNotIn("FIX-019 方向性翻转", mode)


class CommandAndTemplateTests(unittest.TestCase):
    def test_router_and_init_point_at_b3(self):
        router = read(ROUTER)
        self.assertIn("提问按主技能 B3 三关", router)
        self.assertIn("已授权直接继续并通知，需要新授权才问", router)
        self.assertNotIn("逐问复核示例", router)
        init = read(INIT)
        for phrase in ("提问按主技能 B3", "默认不停、不问", "静止点需要新授权才问"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, init)
        self.assertNotIn("要什么、哪些结果不可反悔、愿不愿担风险、给不给授权四类事项使用 AskUserQuestion", init)

    def test_review_type_is_inferred(self):
        self.assertIn("按单元所处阶段与改动路径推定；推不出唯一类型时按该单元适用的全部审查（all）执行，不问用户",
                      read(REVIEW))

    def test_agents_entry_points_at_b3(self):
        for text, phrases in (
            (read(AGENTS).splitlines()[14],
             ("提问按主技能 B3", "默认不停、不问", "静止点需要新授权才问")),
            (read(DSH),
             ("提问按主技能 B3", "默认不停、不问", "需要新授权才问")),
        ):
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, text)

    def test_tools_drops_the_review_step(self):
        tools = read(TOOLS)
        self.assertNotIn("逐问复核示例", tools)
        self.assertNotIn("record review", tools)
        self.assertIn("所有提问单同一套机检", tools)

    def test_templates_do_not_ask_for_priority_at_the_rest_point(self):
        self.assertIn("已授权直接继续并通知；需要新授权才问", read(PERSONA))
        self.assertIn("已授权直接继续并通知，需要新授权才问", read(DSH))


if __name__ == "__main__":
    unittest.main()
