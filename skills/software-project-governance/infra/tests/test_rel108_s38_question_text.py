"""The question protocol and its published entry points use the same decision rules."""
from pathlib import Path
import re
import sys
import unittest


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from question_shapes import FIXED_SHAPES
from sync_entry_projection import load_canonical_templates, render_thin_pointer


def section(text, heading):
    match = re.search(r"^(#{1,6}) " + re.escape(heading) + r"[^\n]*$", text, re.M)
    if not match:
        raise AssertionError(f"Missing {heading}")
    remainder = text[match.end():]
    return re.split(r"^#{1," + str(len(match[1])) + r"} ", remainder, maxsplit=1, flags=re.M)[0]


class QuestionProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.protocol = (ROOT / "skills/software-project-governance/references/behavior-protocol.md").read_text(encoding="utf-8")

    def test_questions_follow_the_live_shape_table_and_machine_checks(self):
        # FIX-708 R1 (design §4.1; DEC-640/P11): the per-question Design
        # Reviewer wording review is cancelled. Every sheet goes through one
        # machine check; necessity is decided by B3, not by this paragraph.
        questions = section(self.protocol, "M5.3 ")
        paragraph, = [line for line in questions.splitlines() if line.startswith("**提问单**")]
        actual = re.search(r"八种（([^）]+)）", paragraph)
        self.assertIsNotNone(actual)
        self.assertEqual(actual[1].split("、"), [shape["name"] for shape in FIXED_SHAPES.values()])
        for rule in ("每问属于四类之一", "要什么、哪些结果不可反悔、愿不愿担风险、给不给授权",
                     "两个声明：可逆、在已授权范围内", "不可反悔、担风险两类不答时等到用户的答复",
                     "两个声明都为真才可以", "当轮登记",
                     "都不改变提问通道", "命令不可用或清单损坏",
                     "是否需要问由 B3 三关判定", "不再设人工措辞复核"):
            with self.subTest(rule=rule):
                self.assertIn(rule, paragraph)
        self.assertNotIn("复核要求跟事项走", paragraph)
        self.assertNotIn("等不到复核人", paragraph)

    def test_technical_acceptance_details_stay_out_of_the_question_sheet(self):
        questions = section(self.protocol, "M5.3 ")
        technical, = [line for line in questions.splitlines() if line.startswith("**技术判断不是关键决策**")]
        self.assertIn("验收命令、预期输出、非用户可察觉的工程阈值与 demo 证据的推导", technical)
        sheet, = [line for line in questions.splitlines() if line.startswith("**提问单**")]
        self.assertIn("技术性验收细节不因缺失进提问单", sheet)
        self.assertIn("产品级完成定义或用户可察觉的质量目标有歧义才问", sheet)

    def test_templates_render_the_b3_pointer(self):
        # FIX-708 R1 (design §1.3/§2 items 28-31/37/38): entry templates and
        # the DSH thin pointer stop copying the four categories; they point
        # at SKILL.md B3 and keep question-batch check as the machine entry.
        templates = load_canonical_templates(ROOT)
        templates["secondary-thin"] = render_thin_pointer(templates["secondary-thin"], "CLAUDE.md")
        for profile in ("lightweight", "standard", "strict", "secondary-thin"):
            with self.subTest(profile=profile):
                self.assertIn("提问按主技能 B3", templates[profile])
                self.assertIn("默认不停、不问", templates[profile])
                self.assertIn("question-batch check", templates[profile])
                self.assertNotIn("要什么、哪些结果不可反悔、愿不愿担风险、给不给授权四类事项", templates[profile])
        dsh = (ROOT / "adapters/dsh/AGENTS.md.template").read_text(encoding="utf-8")
        choices, = [line for line in section(dsh, "第一动作").splitlines() if line.startswith("3. ")]
        for rule in ("提问按主技能 B3 三关", "默认不停、不问", "question-batch check"):
            self.assertIn(rule, choices)

    def test_notifications_escalation_and_lease_boundaries(self):
        report = section(self.protocol, "M1.1 ")
        self.assertIn("向用户呈现结果（纯通知，M5.4b）", report)
        loop = section(self.protocol, "M7.4 ")
        start = loop.index("4.6 **Review 闭环状态机")
        stop = loop.index('不得自行"拍板通过"。', start)
        outlet = loop[start:stop]
        for rule in ("固定形状表里的「复审未通过的升级出口」", "共两问",
                     "两问的答复相抵时不执行任何一项", "再相抵升级 Architect",
                     "两问不答时都等到用户的答复"):
            self.assertIn(rule, outlet)
        locks = section(self.protocol, "M7.6a ")
        self.assertIn("只有用户明确指示强制重新 dispatch 时才覆盖锁", locks)
        # FIX-708 R6 (DEC-638/P11): the decision-maker column follows M9; a
        # direct user instruction is recorded as the user's original words.
        self.assertIn("决策人写「用户（原话）」", locks)

    def test_reviewer_role_and_inter_agent_communication(self):
        # FIX-708 R3 (design §4.1-§4.2; DEC-640/P11): the Design Reviewer no
        # longer reviews question sheets per question; its section and trigger
        # are gone, while the independent design review remains.
        skill = (ROOT / "skills/design-review/SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("提问单复核", skill)
        for rule in ("独立验证边界与失败条件", "用真实样本挑战最可能造成后果的假设"):
            self.assertIn(rule, skill)
        role = (ROOT / "agents/design-reviewer.md").read_text(encoding="utf-8")
        row, = [line for line in role.splitlines() if line.startswith("| design-review |")]
        self.assertIn("ADR 独立审查", row)
        self.assertNotIn("提问单复核", row)
        self.assertNotIn("或送审提问单时", role)
        communication = (ROOT / "skills/software-project-governance/references/agent-communication-protocol.md").read_text(encoding="utf-8")
        for rule in ("escalation 上下文区分（两种触发源）", "题面以行为协议 M7.4 第 4.6 步的两问为准",
                     "只有要取消任务时才按 M5.3「提问单」问用户"):
            self.assertIn(rule, communication)
        self.assertNotIn("(1) 用户介入裁决 (2) 拆分任务降低复杂度", communication)
        self.assertNotIn("(1) 继续等待 (2) 强制重新 dispatch (3) 取消任务", communication)

    def test_pending_items_and_channel_failure_are_visible_in_the_brief(self):
        unanswered = section(self.protocol, "M5.6 ")
        self.assertIn("question-batch record provisional", unanswered)
        self.assertIn("落入上述七类的暂行事项阻断发布", unanswered)
        self.assertIn("决定本身保持待决", unanswered)
        brief = section(self.protocol, "M5.7 ")
        for rule in ("question-batch list --json", "通道可用而清单为空：写无",
                     "等您决定的在前、按推荐暂行推进的在后", "提问通道暂时不可用",
                     "读不到写数目未知", "可以直接用一句话答复"):
            self.assertIn(rule, brief)


if __name__ == "__main__":
    unittest.main()
