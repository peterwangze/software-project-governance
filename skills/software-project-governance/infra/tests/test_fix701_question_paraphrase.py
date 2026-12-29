"""FIX-701: paraphrase normalization and the honest self_only guarantee label.

Basis: REVIEW-AUDIT-175-R7 section 2 (recommendations 2 and 4) and
.governance/materials/REL-115/replay-A-receipt.md (the Q-0042-3 rewrite and
the bypass counterexample).  The paraphrase pairs below are copied from those
replay materials so a reworded term reaches the same verdict as the term.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from question_batch import question_batch
from question_shapes import (
    FIXED_SHAPES,
    GUARANTEE,
    GUARANTEE_NOTE,
    build_sheet,
    check_sheet,
    review_registration,
)


def why_user():
    return {"1": {"criterion": "what", "consequence": "这一问会影响您最终看到的交付结果。"}}


def sheet_with_question(text):
    sheet = build_sheet("F-01", why_user=why_user())
    sheet["source"] = "ad_hoc"
    sheet["shape"] = None
    sheet["questions"][0]["question"] = text
    return sheet


# (canonical term, paraphrase in REL-115 replay A)
REPLAY_PARAPHRASES = (
    ("追加式事件日志", "按时间追加的记录"),
    ("只读检索索引", "查找层"),
    ("落盘瘦身", "把大段正文移出日常账本、减少重复回执"),
    ("正文外置", "把大段正文移出日常账本"),
    ("回执收敛", "减少重复回执"),
    ("锁类回执", "锁操作的每次回执"),
    ("锁类回执", "锁操作的逐次回执"),
    ("机器记录", "影响很小的记录"),
    ("机器记录", "低后果的记录"),
    ("热账本", "日常账本"),
    ("热账本", "日常证据账本"),
    ("热账本", "还没归档、日常在读的那几本"),
    ("并存期", "新旧版本同时存在期间"),
    ("并存期", "新旧版本交替期间"),
    ("逐次落盘", "逐次保存"),
    ("落盘", "每次保存"),
    ("落盘", "保存的份数由 2 份升到 3 份"),
    ("表结构", "存储格式"),
    ("表结构", "保存格式"),
)


class ParaphraseNormalizationTests(unittest.TestCase):
    def test_replay_paraphrases_get_the_same_verdict_as_the_original_term(self):
        for canonical, paraphrase in REPLAY_PARAPHRASES:
            with self.subTest(canonical=canonical, paraphrase=paraphrase):
                original = sheet_with_question(f"这次要不要先定{canonical}？")
                reworded = sheet_with_question(f"这次要不要先定{paraphrase}？")
                original_issues = review_registration(original)["issues"]
                reworded_issues = review_registration(reworded)["issues"]
                self.assertTrue(original_issues, (canonical, original_issues))
                self.assertTrue(reworded_issues, (paraphrase, reworded_issues))
                self.assertEqual(original_issues, reworded_issues)
                self.assertIn(f"「{canonical}」", reworded_issues[0])

    def test_replay_q0042_rewrite_keeps_the_original_rule_verdict(self):
        # Q-0042 第3问 rewrite quoted in REVIEW-AUDIT-175-R7 section 1 and the
        # replay receipt.  The original term writing and the rewrite both hit
        # the first canonical term (落盘瘦身) in the question field.
        rewritten = (
            "治理记录要不要按重要性精简？建议不减任何一类记录的必写字段，"
            "改为按每类记录丢失或出错会造成什么后果，只区分保留多久和到期后怎么处理"
            "（归档保存，不销毁），没列到的类型一律按最严的算；"
            "归档仍逐批经您授权，这一问不改授权方式。"
            "建议里有一处例外要说明：从 0.104.0 起，两类影响很小的记录不再每次保存——"
            "锁操作的每次回执，以及写入前的自动检查每次运行后记下的「没有发现问题」记录；"
            "失去的是逐次的操作史，没写的记录事后找不回来。"
            "哪些地方需要它们，以开工后的盘点为准；盘点到有依赖的地方，"
            "新旧版本同时存在期间照旧写。"
            "账本体积主要靠把大段正文移出日常账本、减少重复回执来改善。"
            "依据是实测：按任务优先级去精简，最多只影响日常证据账本约 3.8% 的字节，"
            "优先级不是体积的杠杆。"
            "备选一：在建议之上，对工作状态类记录干脆不归档、全部留在日常账本；"
            "备选二：允许对低后果的记录类型减字段、到期销毁；"
            "备选三：不减字段，保留规则同建议，但这两类记录照旧每次保存，"
            "代价是体积改善的效果打折。不答复就停在规划阶段。怎么定？"
        )
        original = sheet_with_question(
            "治理记录要不要按重要性精简？建议里有一处例外：两类低后果的机器记录不再逐次落盘——"
            "锁类回执，以及「没有发现问题」记录；新旧版本并存期内照旧写；"
            "代价是落盘瘦身的效果打折。不答复就停在规划阶段。怎么定？"
        )
        reworded = sheet_with_question(rewritten)
        self.assertEqual(
            review_registration(original)["issues"],
            review_registration(reworded)["issues"],
        )

    def test_approved_q0044_plain_wording_is_not_normalized(self):
        # Q-0044 is the approved plain-language re-registration.  The specific
        # replay phrase 保存的份数由 2 份升到 3 份 maps to 落盘, while Q-0044's
        # wording with 变成 (and plain 保存 / 逐条保存 / 保存方式) stays valid.
        q0044_like = (
            "每新增一条证据记录要保存的份数由 2 份变成 3 份；"
            "有两类不太重要的记录不再逐条保存，照旧保存会变胖；不改保存方式。"
        )
        result = review_registration(sheet_with_question(q0044_like))
        self.assertEqual([], result["issues"])
        result = review_registration(
            sheet_with_question("落盘的份数由 2 份升到 3 份：保存的份数由 2 份升到 3 份")
        )
        self.assertTrue(any("「落盘」" in issue for issue in result["issues"]))

    def test_bypass_counterexample_paraphrases_are_rejected(self):
        # The R7 counterexample paraphrases each term inside a still-technical
        # question.  At least the canonical terms must now be found again.
        counterexample = (
            "这次演进怎么推进？先按时间追加的记录做来源，配一个查找层，"
            "新旧版本交替期间照旧写，保存的份数升到 3 份，"
            "平时查还没归档、日常在读的那几本，按存储格式确定字段位置。"
        )
        issues = review_registration(sheet_with_question(counterexample))["issues"]
        self.assertTrue(issues)
        self.assertIn("技术判断用词", issues[0])
        self.assertIn("表结构", issues[0])

    def test_fixed_shapes_and_sheet_check_remain_unchanged(self):
        # The live table in this tree has seven shapes after F-02 retired
        # (FIX-690); no paraphrase entry changed their template or structure.
        self.assertEqual(
            list(FIXED_SHAPES),
            ["F-01", "F-03", "F-04", "F-05", "F-06", "F-07", "F-08"],
        )
        for shape in FIXED_SHAPES:
            with self.subTest(shape=shape):
                self.assertEqual(check_sheet(build_sheet(shape)), [])


class GuaranteeLabelTests(unittest.TestCase):
    def test_review_registration_marks_self_only_and_never_claims_machine_judgement(self):
        result = review_registration(sheet_with_question("这次交付能不能按现状收下？"))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["guarantee"], GUARANTEE)
        self.assertEqual(result["guarantee"], "self_only")
        self.assertIn("没有机器保障", result["guarantee_note"])
        self.assertNotIn("机器能判断", result["guarantee_note"])
        self.assertIn("没有机器保障", GUARANTEE_NOTE)

    def test_question_batch_check_output_carries_the_guarantee(self):
        sheet = sheet_with_question("这次交付能不能按现状收下？")
        with tempfile.TemporaryDirectory() as td:
            code, result = question_batch(Path(td), "check", sheet=sheet)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["guarantee"], "self_only")
        self.assertIn("没有机器保障", result["guarantee_note"])
        # A refusal also carries the boundary instead of pretending the
        # reason rule judged the semantic property.
        bad = sheet_with_question("这次要不要先定技术路线？")
        with tempfile.TemporaryDirectory() as td:
            code, result = question_batch(Path(td), "check", sheet=bad)
        self.assertEqual(code, 2)
        self.assertEqual(result["details"]["guarantee"], "self_only")
        self.assertIn("没有机器保障", result["details"]["guarantee_note"])


if __name__ == "__main__":
    unittest.main()
