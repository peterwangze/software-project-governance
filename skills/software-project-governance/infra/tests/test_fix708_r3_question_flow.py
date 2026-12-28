"""FIX-708 R3 — one machine gate for every sheet; per-question review cancelled.

Basis: redo-rules.r0.md §4.1-4.4 and ledger item 27; DEC-640 (a review step
that exists only to ask is a blocker) and P11 (old tests that pin the review
gate are adjusted, not the implementation bent to keep them).
"""

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from question_batch import _fingerprint, question_batch
from question_shapes import build_sheet, review_registration
from checks.question_checks import check_question_channel


def reasons(count=1, consequence="这一问会影响您最终看到的交付结果。"):
    return {str(i): {"criterion": "what", "consequence": consequence}
            for i in range(1, count + 1)}


class FixedShapeMachineGateTests(unittest.TestCase):
    def test_build_sheet_has_no_preset_why_user(self):
        sheet = build_sheet("F-01")
        self.assertNotIn("why_user", sheet)
        result = review_registration(sheet)
        self.assertTrue(any("why_user" in issue for issue in result["issues"]), result)
        fixed = build_sheet("F-01", why_user=reasons())
        self.assertEqual(review_registration(fixed)["issues"], [])

    def test_fixed_shape_why_user_uses_the_same_rules(self):
        bad = build_sheet("F-01", why_user=reasons(consequence="太短"))
        self.assertTrue(any("用户可见后果" in issue for issue in review_registration(bad)["issues"]))
        technical = build_sheet("F-01", why_user=reasons(consequence="这一问决定技术选型和实现路径的取舍。"))
        self.assertTrue(review_registration(technical)["issues"])

    def test_review_registration_has_no_expected_why_user(self):
        result = review_registration(build_sheet("F-01", why_user=reasons()))
        self.assertNotIn("expected_why_user", result)
        self.assertEqual(result["issues"], [])


class BatchFlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".governance").mkdir()
        self.ledger = self.root / ".governance" / "pending-questions.json"
        self.now = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)

    def run_op(self, op, **params):
        return question_batch(self.root, op, now=self.now, **params)

    def new(self, sheet, **params):
        code, result = self.run_op("new", sheet=sheet, **params)
        self.assertEqual(code, 0, result)
        return result["item"]["id"]

    def test_new_and_revise_always_run_the_machine_gate(self):
        missing = build_sheet("F-01")
        code, result = self.run_op("new", sheet=missing)
        self.assertEqual(code, 2)
        self.assertIn("why_user", json.dumps(result, ensure_ascii=False))
        good = build_sheet("F-01", why_user=reasons())
        qid = self.new(good)
        revised = copy.deepcopy(good)
        revised["questions"][0]["header"] = "技术选型确认"
        code, result = self.run_op("revise", id=qid, sheet=revised)
        self.assertEqual(code, 2)
        self.assertIn("技术判断用词", json.dumps(result, ensure_ascii=False))
        revised["questions"][0]["header"] = "交付确认"
        code, result = self.run_op("revise", id=qid, sheet=revised)
        self.assertEqual(code, 0, result)
        self.assertIsNone(result["item"]["review"])

    def test_revise_is_allowed_after_round_two(self):
        good = build_sheet("F-01", why_user=reasons())
        qid = self.new(good)
        data = json.loads(self.ledger.read_bytes())
        data["items"][0]["review_round"] = 2
        self.ledger.write_bytes(json.dumps(data, ensure_ascii=False).encode())
        revised = copy.deepcopy(good)
        # FIX-708 R12N R3-N-4 (DEC-640/P11): a distinct question proves the
        # revision re-freezes the sheet instead of being a no-op.
        revised["questions"][0]["question"] = "这次交付是否可以按现状直接收下？"
        old_sha = _fingerprint(good["questions"])
        code, result = self.run_op("revise", id=qid, sheet=revised)
        self.assertEqual(code, 0, result)
        self.assertIsNone(result["item"]["review"])
        # FIX-708 RN N-1 (DEC-640/P11): accepting a revision must land the new
        # question and its fingerprint, not just return success.
        self.assertEqual(result["item"]["questions"][0]["question"],
                         "这次交付是否可以按现状直接收下？")
        self.assertEqual(result["item"]["question_sha256"], _fingerprint(revised["questions"]))
        self.assertNotEqual(result["item"]["question_sha256"], old_sha)
        # FIX-708 RN N-8: re-read the persisted sheet through list and check
        # the revised question, covering the write/read path as well.
        code, listed = self.run_op("list")
        self.assertEqual(code, 0, listed)
        self.assertEqual(listed["items"][0]["questions"][0]["question"],
                         "这次交付是否可以按现状直接收下？")

    def test_record_review_is_cancelled_with_the_named_error(self):
        good = build_sheet("F-01", why_user=reasons())
        qid = self.new(good)
        code, result = self.run_op(
            "record", id=qid, result="review", review="review.md", conclusions={1: "通过"}
        )
        self.assertEqual(code, 2)
        self.assertIn("逐问复核已取消（DEC-640）；请直接 ask", json.dumps(result, ensure_ascii=False))

    def test_question_channel_does_not_fail_for_missing_review(self):
        good = build_sheet("F-01", why_user=reasons())
        qid = self.new(good)
        code, _ = self.run_op("ask", ids=[qid])
        self.assertEqual(code, 0)
        failures, warnings = check_question_channel(self.root, now=self.now)
        self.assertFalse(any("复核" in failure for failure in failures), failures)


if __name__ == "__main__":
    unittest.main()
