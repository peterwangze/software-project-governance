"""Check 43 distinguishes historical references from operative provisional decisions."""

import sys
import tempfile
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from checks.question_checks import EFFECTIVE_DATE, check_question_channel
from question_batch import question_batch
from question_shapes import build_sheet


class HistoricalRatificationTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "plan-tracker.md").write_text("# Plan Tracker\n", encoding="utf-8")

    def _check(self, content, decider="用户"):
        row = f"| DEC-7 | {EFFECTIVE_DATE} | {decider} | {content} | 样本 |\n"
        (self.gov / "decision-log.md").write_text(row, encoding="utf-8")
        return check_question_channel(self.root)

    def test_formal_ratification_and_marker_cleanup_do_not_need_a_pending_item(self):
        for content in (
            "（1）同步课程表；(3) 追认所有待确认的暂行决定并关闭排课工单；"
            "正文清理已获追认的暂行/待确认标注（附表仍供查阅）。",
            "（4）正式追认全部既有暂行裁决。",
            "用户已正式追认此前的暂行裁决。",
            "用户已追认此前的暂行决定，另采纳教师的建议。",
            "（3）追认此前的暂行决定并关闭 TICKET-101：课程表已经存档。",
            "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8、PLAN-9。",
            "追认此前的暂行决定并关闭 TICKET-101: 追认 PLAN-8。",
            "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8/9/10、PLAN-14..PLAN-19（晚课）。",
            "正文清理已追认的暂行标注（历史课表保留）；另发通知。",
            "活跃正文清理已获追认的暂行/待确认标注（历史选课行与非 PLAN-9 标注保留）。",
            "此前的暂行决定已获用户追认。",
            "清理已追认的“暂行”标注。",
            "活跃正文清理已获追认的“暂行”标注。",
        ):
            with self.subTest(content=content):
                self.assertEqual(self._check(content), ([], []))

    def test_uncertain_negated_and_quoted_actions_still_require_a_question(self):
        for content in (
            "暂行沿用上学期课表。",
            "复查历史暂行裁决。",
            "提及已追认的暂行标注。",
            "用户尚未追认这些暂行决定。",
            "此前的暂行裁决未获用户追认。",
            "不清理已追认的暂行标注。",
            "拟追认此前的暂行决定并关闭排课工单。",
            "如果获批，追认此前的暂行决定并关闭排课工单。",
            "追认此前的暂行决定的建议已撤销。",
            "引用“追认此前的暂行决定并关闭排课工单”。",
            "示例：“（4）正式追认全部既有暂行裁决。”",
            "引用“先核对；(3) 追认此前的暂行决定并关闭排课工单”。",
            "追认此前的暂行决定并关闭排课工单？",
            "追认此前的暂行决定并关闭排课工单的提议已撤销。",
            "追认暂行决定，但并未通过。",
            "追认此前的暂行决定，尚待用户批准。",
            "追认此前的暂行决定并关闭排课工单的申请未获批准。",
            "追认此前的暂行决定并关闭 TICKET-101 的申请未获批准。",
            "追认此前的暂行决定并关闭排课工单，尚待用户批准。",
            "追认此前的暂行决定并关闭 TICKET-101：尚待用户批准。",
            "追认此前的暂行决定并关闭 TICKET-101：",
            "追认此前的暂行决定并关闭 TICKET-101: 追认 PLAN-8 的提议未通过。",
            "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8、待定。",
            "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8/待定。",
            "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8A。",
            "追认此前的暂行决定并关闭 TICKET-101：课程表已经存档？",
            "追认此前的暂行决定并关闭 TICKET-101：课程表已经存档，尚待批准。",
            "追认此前的暂行决定并关闭 TICKET-101：申请尚待批准的课程表已经存档。",
            "追认此前的暂行决定，另待审批。",
            "清理已追认的暂行标注（历史记录尚待用户批准）。",
            "正文清理已追认的暂行标注（历史记录尚待批准后保留）。",
            "正文清理已追认的暂行标注（历史记录拟保留）。",
            "正文清理已追认的暂行标注（历史记录尚在审议中，暂不保留）。",
            "正文清理已追认的暂行标注（历史记录保留)。",
            "追认暂行决定，可以吗？",
            "记录中只出现“暂行”二字。",
            "清理暂行标注。",
        ):
            with self.subTest(content=content):
                self.assertEqual(self._check(content), (
                    ["DEC-7 关联记录不指向暂行事项：正文末尾无有效事项编号"], [],
                ))

    def test_every_ratified_object_and_annotation_must_be_complete(self):
        start = "追认此前的暂行决定并关闭 TICKET-101：追认 "
        for objects in (
            "PLAN-8、PLAN-9、PLAN-10（晚课）。",
            "PLAN-8/9/10、PLAN-14..PLAN-19（除上文所列的学分例外）、"
            "PLAN-20（每周上限 8 节及选修课）、PLAN-21（教室排班）、"
            "PLAN-22（学期时长）与 C3-02 CS Lab 课程默认；另发通知。",
            "PLAN-8(暑期)、PLAN-9（校历）。",
            "PLAN-8、PLAN-9（ABC 延期与课程安排）、PLAN-10（晚课）。",
            "PLAN-8/9、PLAN-10..PLAN-14（AB2 延期与课程安排）与 C3-02 CS 课程默认。",
            "PLAN-8（ROOM_ID / 班级）、PLAN-9（复审上限 3 轮）。",
        ):
            with self.subTest(objects=objects):
                self.assertEqual(self._check(start + objects), ([], []))

        for objects in (
            "PLAN-8、PLAN-9、待定。",
            "PLAN-8、PLAN-9（尚待用户批准）。",
            "PLAN-8、PLAN-9（审议中）。",
            "PLAN-8、PLAN-9（已作废）。",
            "PLAN-8、PLAN-9（审核中）、PLAN-10（晚课）。",
            "PLAN-8、PLAN-9(搁置)。",
            "PLAN-8、PLAN-9（审 议 中）。",
            "PLAN-8、PLAN-9（在审）。",
            "PLAN-8、PLAN-9（送审中）。",
            "PLAN-8、PLAN-9（核准中）。",
            "PLAN-8、PLAN-9（报批中）。",
            "PLAN-8、PLAN-9（ABC 延期与核准中）。",
            "PLAN-8、PLAN-9（ABC 延期与）。",
            "PLAN-8、PLAN-9（延期与课程安排）。",
            "PLAN-8、PLAN-9（under review）。",
            "PLAN-8、PLAN-9（on hold）。",
            "PLAN-8、PLAN-9（延期）。",
            "PLAN-8、PLAN-9（延期审议）。",
            "PLAN-8、PLAN-9（ABC 延期）。",
            "PLAN-8、PLAN-9（ABC 延期与课程安排尚待批准）。",
            "PLAN-8、PLAN-9、PLAN-10（用户尚未同意）。",
            "PLAN-8、PLAN-9、PLAN-10（拟通过）。",
            "PLAN-8、PLAN-9（已追认）。",
            "PLAN-8、PLAN-9（如果开课）。",
            "PLAN-8、PLAN-9（是否开课）。",
            "PLAN-8、PLAN-9（晚课？）。",
            "PLAN-8、PLAN-9（拒绝）。",
            "PLAN-8、PLAN-9（已 驳 回）。",
            "PLAN-8、PLAN-9（pending approval）。",
            "PLAN-8、PLAN-9（计划采纳）。",
            "PLAN-8、PLAN-9（  ）。",
            "PLAN-8、PLAN-9（晚课)。",
            "PLAN-8、PLAN-9（晚课）的提案。",
            "PLAN-8、PLAN-9、PLAN-10/。",
            "PLAN-8、PLAN-9、PLAN-10..。",
            "PLAN-8、PLAN-9、。",
            "PLAN-8、PLAN-9与 C3-02 默认。",
            "PLAN-8、PLAN-9与 C3-02 CS 课程默认，尚待批准。",
            "PLAN-8、PLAN-9与 C3-02 拟议课程默认。",
            "PLAN-8、PLAN-9与 C3-02 审议中 课程默认。",
            "PLAN-8、PLAN-9、PLAN-10；暂行调整课程。",
        ):
            with self.subTest(objects=objects):
                self.assertEqual(self._check(start + objects), (
                    ["DEC-7 关联记录不指向暂行事项：正文末尾无有效事项编号"], [],
                ))

    def test_a_new_provisional_action_in_the_same_decision_is_never_hidden(self):
        for content in (
            "追认此前的暂行决定并关闭排课工单，暂行保留新课表。",
            "追认此前的暂行决定并关闭排课工单同时暂行保留新课表。",
            "暂行保留新课表；（4）正式追认全部既有暂行裁决。",
            "正文清理已追认的暂行标注；另暂行调整上课时间。",
            "清理已追认的“暂行”标注（新课表暂行）。",
            "追认此前的暂行决定并关闭 TICKET-101：周末暂行保留新课表。",
            "追认此前的暂行决定并关闭暂行工单。",
        ):
            with self.subTest(content=content):
                self.assertEqual(self._check(content), (
                    ["DEC-7 关联记录不指向暂行事项：正文末尾无有效事项编号"], [],
                ))

    def _record_provisional(self, unit, **link):
        sheet = build_sheet(
            "F-01",
            refs={"unit": unit},
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "这一问会影响您最终看到的交付结果。",
                }
            },
        )
        rc, result = question_batch(self.root, "new", sheet=sheet)
        self.assertEqual(rc, 0, result)
        qid = result["item"]["id"]
        assumption = {key: "经核对，本次排程可在本地恢复到原先的状态"
                      for key in ("assumption", "basis", "reversibility", "validation", "rollback")}
        rc, result = question_batch(self.root, "record", id=qid, result="provisional",
                                    assumption=assumption, **link)
        self.assertEqual(rc, 0, result)
        return qid

    def test_links_require_an_operative_decision_in_both_directions(self):
        qid = self._record_provisional("PLAN-1", decision="DEC-7")
        history = "追认此前的暂行决定并关闭排课工单"
        mixed = history + "，暂行调整验收时间"
        self.assertEqual(self._check(f"{mixed}，事项 {qid}", "协调者"), ([], []))
        self.assertEqual(self._check(f"{mixed}，事项 Q-9988", "协调者"), (
            ["DEC-7 关联记录不指向暂行事项：Q-9988"], [],
        ))
        for content in (history, "用户已追认此前的暂行决定，另采纳教师的建议"):
            with self.subTest(content=content):
                self.assertEqual(self._check(f"{content}，事项 {qid}", "协调者"), (
                    [f"{qid} 关联的是决定行而不合规：DEC-7"], [],
                ))

    def test_enumeration_cannot_replace_or_hide_a_linked_new_decision(self):
        qid = self._record_provisional("PLAN-1", decision="DEC-7")
        other = self._record_provisional("PLAN-2")
        history = "追认此前的暂行决定并关闭 TICKET-101：追认 PLAN-8、PLAN-9（ABC 延期与课程安排）、PLAN-10"
        with self.subTest(content=history):
            self.assertEqual(self._check(f"{history}，事项 {qid}", "协调者"), (
                [f"{qid} 关联的是决定行而不合规：DEC-7"], [],
            ))
        for content in ("暂行调整课程", history + "；另暂行调整课程"):
            with self.subTest(content=content):
                self.assertEqual(self._check(f"{content}，事项 {qid}", "协调者"), ([], []))
                self.assertEqual(self._check(content, "协调者"), (
                    ["DEC-7 关联记录不指向暂行事项：正文末尾无有效事项编号"], [],
                ))
                self.assertEqual(self._check(f"{content}，事项 {other}", "协调者"), (
                    [f"{qid} 关联的决定 DEC-7 回指另一事项 {other}"], [],
                ))


if __name__ == "__main__":
    unittest.main()
