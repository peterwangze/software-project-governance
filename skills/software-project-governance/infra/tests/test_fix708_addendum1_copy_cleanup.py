"""FIX-708 R1 rework — addendum-1 ledger items 45-47 and wording residuals.

Basis: redo-rules.r0-addendum-1.md (2026-12-19) and REVIEW-FIX-708-R1;
DEC-638/639/640 + P11 for the test adaptations. R1/R2 remain the base.
"""

import re
import sys
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

PROTOCOL = ROOT / "skills/software-project-governance/references/behavior-protocol.md"
BOUNDARY = ROOT / "skills/software-project-governance/references/interaction-boundary.md"
DETAILS = ROOT / "skills/software-project-governance/references/behavior-contract-details.md"
FAILURES = ROOT / "skills/software-project-governance/references/agent-failure-modes.md"
OVERVIEW = ROOT / "commands/governance/overview.md"
OVERVIEW_MIRROR = ROOT / "project/e2e-test-project/commands/governance/overview.md"
POLICY = ROOT / "skills/software-project-governance/core/templates/user-interruption-policy.md"


def read(path):
    return path.read_text(encoding="utf-8")


class OverviewPointerTests(unittest.TestCase):
    def test_line_92_is_a_b3_pointer_and_mirror_matches(self):
        text = read(OVERVIEW)
        self.assertIn("- **关键决策**——提问按主技能 B3 三关", text)
        self.assertNotIn("关键决策永远停下来**：范围变更", text)
        self.assertEqual(OVERVIEW.read_bytes(), OVERVIEW_MIRROR.read_bytes())
        self.assertIn("- **非关键决策自动执行**", text)


class DeliveryReviewDefinitionTests(unittest.TestCase):
    """FIX-708 R12N N-1: M7.4 step 4's product definition, not step 6."""

    def test_step4_note_keeps_the_product_definition(self):
        # FIX-708 R12N N-1 (DEC-640/P11): the old step-4 line defined "成品";
        # the rewritten line still asks P0 tasks to judge it, so the definition
        # returns verbatim in the note while the note still says the governance
        # file list does not trigger user delivery review.
        protocol = read(PROTOCOL)
        note, = [line for line in protocol.splitlines()
                 if line.startswith("   > 治理关键文件清单")]
        self.assertIn("不触发用户交付审查", note)
        self.assertIn(
            "成品定义（供步骤 1 的判定）：成品是这次改动里属于产品的部分：产品代码（测试与夹具除外）"
            "与承载设计决策、设计的产品文档；只改治理记录、测试与夹具、构建与 CI 配置、"
            "调研与评审记录，或不改变行为的重构，不算成品。",
            protocol,
        )


class RestPointNavigationStep6Tests(unittest.TestCase):
    """FIX-708 R12N N-6: these guard step 6's rest-point navigation, not the
    delivery review."""

    def test_step6_intro_does_not_confirm_by_mode(self):
        protocol = read(PROTOCOL)
        intro = [l for l in protocol.splitlines() if l.startswith("6. **回父目标；静止点导航**")][0]
        self.assertNotIn("按操作权限模式确认或继续", intro)
        self.assertIn("下一步在已确认计划与授权内直接继续并通知，需要新授权才按 B3／M5.8 问", intro)
        self.assertNotIn("M5.2 表内的事项", intro)
        self.assertIn("过 B3 三关的事项", intro)

    def test_m58_still_points_at_b3(self):
        protocol = read(PROTOCOL)
        self.assertNotIn("M5.2 表内的事项", protocol)
        self.assertIn("过 B3 三关的事项", protocol)

    def test_6c_card_and_option_conditions(self):
        protocol = read(PROTOCOL)
        # FIX-708 R12N N-2 (DEC-638/P11): cards are shown with the navigation
        # briefing whenever candidates exist; only when asking is the card
        # required before AskUserQuestion.
        self.assertIn("有候选时，MUST 随导航简报为每项候选呈现一张三要素推荐卡", protocol)
        self.assertIn("确实要提问时，卡片 MUST 在调用 AskUserQuestion 前", protocol)
        self.assertIn("确实要提问时，MUST 通过 AskUserQuestion 呈现短选项", protocol)
        self.assertIn("需要新授权的候选 MUST NOT 默认自主执行", protocol)
        self.assertNotIn("由用户确认或改选；MUST NOT 默认自主执行", protocol)
        # FIX-708 R12N N-3 (DEC-640/P11): the rule text uses the three labels
        # the narrowed F-03 accepts, and every surface that names that option
        # uses the same label.
        self.assertIn("「授权并继续」「先暂停」「换次会话继续」", protocol)
        self.assertNotIn("自主执行推荐项", protocol)
        self.assertNotIn("选项含「先收工换 session」「暂停」", protocol)
        self.assertNotIn('用户明确选择"暂停"或"先收工换 session"', protocol)
        for path in (PROTOCOL, DETAILS, ROOT / "commands/governance.md",
                     ROOT / "project/e2e-test-project/commands/governance.md"):
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertNotIn("先收工换 session", read(path))


class M76ExpiredLockTakeoverTests(unittest.TestCase):
    """M7.6 lock TTL takeover; FIX-709 G5 N-12."""

    def test_m76_expired_lock_takeover_is_stated(self):
        # FIX-709 G5 N-12: the protocol matches the committed takeover
        # behavior and the remaining active_tasks entry.
        protocol = read(PROTOCOL)
        self.assertIn("过期的锁可以直接接管，并在取锁回执中写 `reclaimed_expired_lock` 披露行",
                      protocol)
        self.assertIn(
            "原持有者的 `active_tasks` 条目保留时，它须先 `locks-release` 才能再取锁", protocol)


class InterruptionPacketTests(unittest.TestCase):
    def test_template_budget_is_guidance_only(self):
        text = read(POLICY)
        self.assertIn("When to ask is governed by the main skill's B3 three gates", text)
        self.assertIn("Orchestration guidance only", text)
        self.assertIn("re-asking unanswered questions when the user returns does not count", text)
        self.assertNotIn("At most one user interruption per work unit", text)
        # Required machine keys and critical triggers survive.
        for key in ("interruption_policy:", "critical_triggers:", "auto_execute:",
                    "assumption_record:", "interruption_budget:"):
            self.assertIn(key, text)

    def test_execution_packet_default_matches(self):
        source = (INFRA / "execution_packet.py").read_text(encoding="utf-8")
        self.assertIn("Orchestration guidance only", source)
        self.assertNotIn("At most one user interruption per work unit", source)


class WordingResidualTests(unittest.TestCase):
    def test_failure_mode_uses_design_phrase(self):
        text = read(FAILURES)
        self.assertIn("该问而没问", text)
        self.assertNotIn("该问的没问", text)

    def test_m54b_example_is_conditional(self):
        protocol = read(PROTOCOL)
        line = [l for l in protocol.splitlines() if "我已完成 X，要继续吗" in l][0]
        self.assertIn("只在过 B3 三关后、确实需要用户裁决时才改用 AskUserQuestion", line)

    def test_boundary_preface_and_batch_lines_agree(self):
        text = read(BOUNDARY)
        self.assertIn("哪些按 SKILL.md B3 三关判定需要用户输入", text.splitlines()[2])
        self.assertNotIn("完成后统一确认", text)
        self.assertIn("需要新授权的下一步才按 B3 问", text)
        # FIX-708 R12N N-5 (DEC-640/P11): stopping to ask "what next" is a
        # violation whether or not a recommendation is attached.
        self.assertIn('任务完成后停下来问"接下来做什么"（有无推荐都一样）', text)
        self.assertNotIn("（无推荐）", text)

    def test_contract_details_quotes_the_new_skill_line(self):
        text = read(DETAILS)
        self.assertIn("用户交互只在过 B3 三关后发生；已授权即可逆的推进直接做", text)
        self.assertNotIn("只在 critical triggers 触发时打断", text)


if __name__ == "__main__":
    unittest.main()
