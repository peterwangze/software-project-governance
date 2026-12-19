"""FIX-708 R5 — a registered ruling changes coordinator behavior at once.

Basis: redo-rules.r0.md §6.1-6.2; DEC-638, DEC-640 and P11. These are text
contracts: no new command and no change to governance_store.py's write
interface.
"""

import re
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
PROTOCOL = ROOT / "skills/software-project-governance/references/behavior-protocol.md"
TEMPLATE = ROOT / "skills/software-project-governance/core/templates/decision-log.md"


def section(text, prefix):
    match = re.search(r"^## " + re.escape(prefix) + r".*$", text, re.M)
    if not match:
        raise AssertionError(f"Missing section {prefix}")
    remainder = text[match.end():]
    following = re.search(r"^## ", remainder, re.M)
    return remainder[:following.start()] if following else remainder


class RulingEffectiveTests(unittest.TestCase):
    def test_registered_ruling_applies_immediately_and_conflicts_are_fixed_together(self):
        m9 = section(PROTOCOL.read_text(encoding="utf-8"), "M9.")
        for rule in (
            "用户裁决立即改变协调者行为。",
            "裁决登记之时起生效，不以已装版本或旧条文为准；与裁决冲突的条文、检查、用例在同一改动里修正，"
            "不得以「由后续版本承载」为由继续按旧规则执行。",
            "后一条裁决取代前一条时，决定正文必须列出它取代了什么（决定号与句子）；做不到的如实披露，"
            "并让机器检查的相反读数标为「已被裁决取代」。",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, m9)

        for label in ("**用户裁决立即改变协调者行为。**", "**DEC-635 的那一句**"):
            with self.subTest(label=label):
                self.assertIn(label, m9)
        retired = "若这条线再次到限，按协议再次升级请用户裁决"
        self.assertEqual(m9.count(retired), 1)
        self.assertIn("自 DEC-638 第 (1) 项起失效，不得再引用", m9)
        self.assertIn("今后登记在用户名下的决定不得写这类句子", m9)

    def test_decision_maker_column_has_three_forms_and_the_template_rule(self):
        protocol = PROTOCOL.read_text(encoding="utf-8")
        m9 = section(protocol, "M9.")
        self.assertIn("**决定记录的决策人栏**", m9)
        self.assertIn(
            "协调者起草、用户在提问单里选选项的，写「用户经提问单选选项，正文由协调者起草」；"
            "用户原话裁决写「用户（原话）」；协调者自定写「协调者」。"
            "不得把协调者起草的正文只写「用户」。",
            m9,
        )
        self.assertIn("决策记录的决策人写实际决策人。", protocol)

        template = TEMPLATE.read_text(encoding="utf-8")
        rules = template.split("## 使用规则", 1)[1]
        self.assertIn(
            "决策人栏按实际起草方写；协调者起草、用户选选项的，"
            "写明『用户经提问单选选项，正文由协调者起草』。",
            rules,
        )


if __name__ == "__main__":
    unittest.main()
