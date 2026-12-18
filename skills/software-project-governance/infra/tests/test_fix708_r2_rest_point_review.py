"""FIX-708 R2 — rest point, delivery review and the narrowed F-03 shape.

Basis: design redo-rules.r0.md §3 (3.1-3.4) and ledger items 6/12/15/16/23/36/37;
DEC-638/DEC-639/DEC-640 and principle P11 (old tests are not authority when
they pin a rule the user has replaced).

R1 already landed §3.1, the task-sorting/anti-interrupt rows and the two
templates; this guard only covers the R2 deltas.
"""

import copy
import re
import sys
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))
BOUNDARY = ROOT / "skills/software-project-governance/references/interaction-boundary.md"
PROTOCOL = ROOT / "skills/software-project-governance/references/behavior-protocol.md"
DETAILS = ROOT / "skills/software-project-governance/references/behavior-contract-details.md"
FAILURES = ROOT / "skills/software-project-governance/references/agent-failure-modes.md"
CHECKLIST = ROOT / "skills/software-project-governance/references/change-impact-checklist.md"


def read(path):
    return path.read_text(encoding="utf-8")


def section(text, heading):
    match = re.search(r"^(#{1,6}) " + re.escape(heading) + r"[^\n]*$", text, re.M)
    if not match:
        raise AssertionError(f"Missing section {heading}")
    remainder = text[match.end():]
    return re.split(r"^#{1," + str(len(match.group(1))) + r"} ", remainder, maxsplit=1, flags=re.M)[0]


class RestPointTests(unittest.TestCase):
    def test_maximum_autonomy_no_longer_asks_when_all_tasks_complete(self):
        body = section(read(BOUNDARY), "maximum-autonomy（最高权限）")
        items = [line.strip() for line in body.splitlines()
                 if re.match(r"^\d+\. ", line.strip())]
        self.assertEqual(len(items), 2)
        self.assertTrue(any("关键决策" in item for item in items))
        self.assertTrue(any("用户显式要求停止" in item for item in items))
        self.assertFalse(any("全部任务完成" in item for item in items))

    def test_c2_does_not_confirm_the_next_step(self):
        body = section(read(DETAILS), "C2")
        line = [l for l in body.splitlines() if l.startswith("2. **完成必推荐")][0]
        self.assertIn("静止点只发简报与推荐卡并通知；需要新授权才问", line)
        self.assertNotIn("default-confirm 下通过 AskUserQuestion 确认下一步", line)


class NarrowF03Tests(unittest.TestCase):
    def setUp(self):
        import importlib
        import question_shapes
        self.shapes = importlib.reload(question_shapes)

    def test_shape_is_the_narrow_authorization_question(self):
        f03 = self.shapes.FIXED_SHAPES["F-03"]
        self.assertEqual(f03["name"], "需要新授权的下一步")
        question, = f03["questions"]
        self.assertEqual(question["question"], "下一步需要您另行授权，您选哪一项，还是先暂停？")
        self.assertEqual([o["label"] for o in question["options"]],
                         ["授权并继续", "先暂停", "换次会话继续"])
        self.assertEqual(question["category"], "authorization")
        self.assertEqual(question["no_answer"], self.shapes.WAIT)
        self.assertIs(question["declarations"]["in_scope"], False)

    def test_authorized_step_cannot_be_wrapped_as_f03(self):
        sheet = self.shapes.build_sheet("F-03")
        sheet["questions"][0].update(
            category="what",
            no_answer=self.shapes.PROCEED,
            declarations={"reversible": True, "in_scope": True},
        )
        self.assertTrue(self.shapes.check_sheet(sheet))

    def test_old_labels_and_name_are_gone(self):
        text = read(ROOT / "skills/software-project-governance/references/behavior-protocol.md")
        self.assertIn("需要新授权的下一步", text)
        self.assertNotIn("静止点的下一步确认", text)
        source = (INFRA / "question_shapes.py").read_text(encoding="utf-8")
        self.assertNotIn("按建议继续", source)


class DeliveryReviewTests(unittest.TestCase):
    def test_step4_has_only_the_product_trigger(self):
        protocol = read(PROTOCOL)
        step = [l for l in protocol.splitlines() if l.startswith("4. **交付物审查")][0]
        self.assertNotIn("两种触发任一成立时", step)
        self.assertNotIn("(a) 完成的任务修改了任何治理关键文件", step)
        self.assertIn("交付审查只对用户看得见、用得上的成品，在自然验收点做一次", step)
        self.assertIn("改治理关键文件不触发用户审查", step)
        self.assertIn("无应答按 M5.6 暂行，提交在答复前不推送", step)
        # The list stays as a definition for step 3 self-audit and D1.
        self.assertIn("治理关键文件清单（供步骤 3 自审计与 D1 引用，不触发用户交付审查）",
                      protocol)

    def test_rationale_names_only_the_product_trigger(self):
        line = [l for l in read(PROTOCOL).splitlines()
                if l.startswith("**为什么审查在 commit 之前")][0]
        self.assertNotIn("本审查在改动触及治理关键文件时触发", line)
        self.assertIn("本审查只在 P0 任务交付用户看得见、用得上的成品时触发", line)

    def test_failure_mode_11_matches(self):
        mode = section(read(FAILURES), "失败模式 11")
        self.assertIn("交付审查只对用户看得见、用得上的成品，在自然验收点做一次", mode)
        self.assertIn("改治理关键文件不触发用户审查", mode)
        self.assertNotIn("改了治理文件未问用户", mode)


class PreemptionAndClosingTests(unittest.TestCase):
    def test_new_task_preemption_continues_within_authorization(self):
        text = read(CHECKLIST)
        self.assertIn("新任务优先级高于在途任务时，在已确认方向与授权内直接抢占、披露被暂停的项", text)
        self.assertNotIn("MUST 通过 AskUserQuestion 确认是否抢占", text)

    def test_closing_does_not_confirm_priority(self):
        text = read(FAILURES)
        self.assertIn("收工只发状态摘要；下次优先级在已确认计划与授权内直接继续", text)
        self.assertNotIn("下一次优先级确认（AskUserQuestion）", text)


if __name__ == "__main__":
    unittest.main()
