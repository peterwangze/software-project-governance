"""S14 protocol guards for independent review and the disposition of review notes."""

import unittest
from pathlib import Path


REFERENCES = Path(__file__).resolve().parents[2] / "references"


def reference(name):
    return (REFERENCES / name).read_text(encoding="utf-8")


def between(text, start, end):
    """Take the body bounded by two unique, ordered Markdown lines."""
    lines = text.splitlines()
    if lines.count(start) != 1 or lines.count(end) != 1:
        raise AssertionError(f"Expected unique boundaries: {start!r}, {end!r}")
    first, last = lines.index(start), lines.index(end)
    if first >= last:
        raise AssertionError(f"Reversed boundaries: {start!r}, {end!r}")
    return lines[first + 1:last]


def review_machine():
    return between(reference("behavior-protocol.md"),
                   "4.6 **Review 闭环状态机（MANDATORY）** ——",
                   '     不得自行"拍板通过"。')


class ReviewNeutralityTests(unittest.TestCase):
    def test_template_review_row_neutral(self):
        table = between(reference("agent-dispatch-template.md"),
                        "## Coordinator 填写", "## 工单修订")
        rows = [line for line in table
                if line.startswith("| 审查工单附加约束 |")]
        self.assertEqual(len(rows), 1)
        for rule in ("不预设、暗示或要求审查结论", "不预设、暗示或要求 `unresolved_blockers` 的取值",
                     "ASCII 机器记号"):
            self.assertIn(rule, rows[0])

    def test_t1_forbids_presupposed_verdict(self):
        triggers = [line for line in review_machine()
                    if line.lstrip().startswith("- **T1（NEEDS_CHANGE 触发复审）**")]
        self.assertEqual(len(triggers), 1)
        self.assertIn("不得预设裁决", triggers[0])
        self.assertIn("unresolved_blockers", triggers[0])

    def test_details_c1_forbids_presupposed_verdict(self):
        clause = between(reference("behavior-contract-details.md"),
                         '<a id="c1"></a>', '<a id="c2"></a>')
        self.assertIn("不得预设裁决", "\n".join(clause))

    def test_c4_carries_the_three_part_conclusion_standard(self):
        # FIX-708 R4 (design §5.1; DEC-638/DEC-640/P11): the old "备注去向"
        # paragraph is replaced by the mandatory scope, re-review and
        # non-convergence standard; the pass semantics stay unchanged.
        lines = review_machine()
        start, = [i for i, line in enumerate(lines) if line.lstrip().startswith("(C4) ")]
        end, = [i for i, line in enumerate(lines) if line.lstrip().startswith("(C5) ")]
        clause = "\n".join(lines[start:end])
        for name in ("**可证明为零**：", "**必改的范围**：", "**复审**：", "**不收敛**："):
            self.assertEqual("\n".join(lines).count(name), 1)
            self.assertIn(name, clause)
        for rule in ("写入与读取采用同一判定", "不带前导零的 ASCII 数字",
                     "首格是 `unresolved_blockers` 的表格行不是这个字段", "把那一行改写成字段行即可",
                     "只限会让结果错误、不安全或违反用户裁决/验收读数的发现",
                     "第 2 轮之后不再新增审查维度",
                     "不改变结果正确性的完整性、前后一致、措辞类发现记备注",
                     "前轮已修复的不再重开，新引入的问题按必改处理",
                     "不升级用户",
                     "`APPROVED_WITH_NOTES` 且 `unresolved_blockers=0` 仍是通过终态",
                     "审查记录工具与字段写法不动"):
            self.assertIn(rule, clause)
        self.assertNotIn("MUST NOT 不做该决定而继续开审查轮次", clause)
