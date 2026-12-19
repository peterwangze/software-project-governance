"""FIX-708 R4 — one conclusion standard for every reviewer.

Basis: redo-rules.r0.md §5.1-5.3; DEC-638, DEC-640 and P11. These are text
contracts: the machine-readable persistence path and field syntax are unchanged.
"""

import sys
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

PROTOCOL = ROOT / "skills/software-project-governance/references/behavior-protocol.md"
STANDARD = ("结论标准按 M7.4 C4：必改限错误/不安全/违反裁决；完整性、一致性、措辞记备注；"
            "复审看前轮处理与改动；不收敛换做法或换人。")


def c4_clause():
    lines = PROTOCOL.read_text(encoding="utf-8").splitlines()
    start, = [index for index, line in enumerate(lines)
              if line.lstrip().startswith("(C4) ")]
    end, = [index for index, line in enumerate(lines)
            if line.lstrip().startswith("(C5) ")]
    return "\n".join(lines[start:end])


class ReviewVerdictStandardTests(unittest.TestCase):
    def test_notes_only_findings_can_pass_with_notes(self):
        clause = c4_clause()
        for rule in (
            "只限会让结果错误、不安全或违反用户裁决/验收读数的发现",
            "不改变结果正确性的完整性、前后一致、措辞类发现记备注，随下一版处理",
            "`APPROVED_WITH_NOTES` 且 `unresolved_blockers=0` 仍是通过终态",
            "审查记录工具与字段写法不动",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, clause)
        for rel in (
            "agents/design-reviewer.md",
            "agents/code-reviewer.md",
            "agents/test-reviewer.md",
            "agents/release-reviewer.md",
            "agents/requirement-reviewer.md",
            "agents/retro-reviewer.md",
        ):
            with self.subTest(role=rel):
                self.assertIn(STANDARD, (ROOT / rel).read_text(encoding="utf-8"))

    def test_second_round_scope_and_non_convergence(self):
        clause = c4_clause()
        for rule in (
            "第 2 轮之后不再新增审查维度",
            "复审**：只看对前轮发现的处理与改动部分；前轮已修复的不再重开，新引入的问题按必改处理",
            "不收敛**：换做法或换审查者；由没有参与该作品的人决定（协调者是作者时换人）。不升级用户",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, clause)
        for rel in (
            "skills/code-review/SKILL.md",
            "skills/test-review/SKILL.md",
            "skills/release-review/SKILL.md",
            "skills/requirement-review/SKILL.md",
            "skills/retro-review/SKILL.md",
            "skills/design-review/SKILL.md",
        ):
            with self.subTest(skill=rel):
                text = (ROOT / rel).read_text(encoding="utf-8")
                self.assertIn("M7.4 C4", text)
                self.assertIn("不收敛换做法或换人", text)


if __name__ == "__main__":
    unittest.main()
