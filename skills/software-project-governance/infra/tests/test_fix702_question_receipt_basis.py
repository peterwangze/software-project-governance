"""FIX-702: design-review receipts carry checkable per-question bases.

Basis: REVIEW-AUDIT-175-R7 section 2 recommendation 1 and 3; DEC-640 keeps
the per-question wording review out of the ask path, while a receipt that is
produced (or stored) must show, for every question, what it decides after
terminology is stripped and which phrases need internal background.  Legacy
receipts without ``bases`` stay readable.
"""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

CLI = INFRA / "verify_workflow.py"

from question_batch import question_batch
from question_shapes import (
    build_sheet,
    review_receipt_issues,
    review_registration,
)


NOW = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)


def why_user():
    return {"1": {"criterion": "what", "consequence": "这一问会影响您最终看到的交付结果。"}}


def sheet():
    draft = build_sheet("F-01", why_user=why_user())
    draft["source"] = "ad_hoc"
    draft["shape"] = None
    return draft


def valid_basis():
    return {
        "1": {
            "decision": "去掉术语后，这一问定的是按现状收下这次交付还是修改或拒绝。",
            "internal_terms": [],
        }
    }


def two_question_sheet():
    draft = sheet()
    draft["questions"].append(copy.deepcopy(draft["questions"][0]))
    draft["why_user"]["2"] = copy.deepcopy(draft["why_user"]["1"])
    return draft


def run_cli(root, *args, input_bytes=None):
    cmd = [
        sys.executable, "-I", "-B", "-X", "utf8", str(CLI),
        "--project-root", str(root), "question-batch", *args,
    ]
    process = subprocess.run(cmd, input=input_bytes, capture_output=True)
    payload = json.loads(process.stdout.decode("utf-8")) if process.stdout else None
    return process.returncode, payload, process.stderr.decode("utf-8", "replace")


class ReceiptEvidenceTests(unittest.TestCase):
    def test_legacy_receipt_without_bases_stays_readable(self):
        legacy = {
            "round": 1,
            "path": "review.md",
            "sha256": "0" * 64,
            "conclusions": {"1": "review_pass"},
        }
        self.assertEqual(review_receipt_issues(legacy, 1), [])

    def test_new_receipt_requires_both_bases_for_every_question(self):
        bases = valid_basis()
        self.assertEqual(review_receipt_issues({"bases": bases}, 1), [])
        # internal_terms may be an empty list, but the field must exist.
        candidate = {"bases": {"1": {"decision": "定的是是否收下。", "internal_terms": []}}}
        self.assertEqual(review_receipt_issues(candidate, 1), [])
        missing_question = {"bases": bases}
        self.assertTrue(review_receipt_issues(missing_question, 2))
        for broken in (
            {},
            {"1": {"decision": "", "internal_terms": []}},
            {"1": {"decision": "定的是是否收下。", "internal_terms": ""}},
            {"1": {"decision": "定的是是否收下。", "internal_terms": "内部叫法"}},
            {"1": {"decision": "定的是是否收下。", "internal_terms": ["好的", ""]}},
            {"1": {"decision": "定的是是否收下。", "internal_terms": 3}},
        ):
            with self.subTest(bases=broken):
                self.assertTrue(review_receipt_issues({"bases": broken}, 1))

    def test_missing_evidence_cannot_be_registered_as_pass(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created = question_batch(root, "new", now=NOW, sheet=sheet())
            self.assertEqual(code, 0, created)
            qid = created["item"]["id"]
            (root / "review.md").write_text("receipt", encoding="utf-8")
            # The old cancelled path still cannot register a receipt without bases.
            code, result = question_batch(
                root, "record", now=NOW, id=qid, result="review",
                review="review.md", conclusions={"1": "通过"},
            )
            self.assertEqual(code, 2)
            self.assertEqual(result["details"]["cause_key"], "question_review_cancelled")
            # A new-format receipt missing either basis is refused as invalid.
            for bases in (
                {"1": {"decision": "", "internal_terms": []}},
                {"1": {"decision": "去掉术语后定的是是否收下。", "internal_terms": []},
                 "2": {"decision": "多余", "internal_terms": []}},
                {"1": {"decision": "去掉术语后定的是是否收下。"}},
            ):
                with self.subTest(bases=bases):
                    code, result = question_batch(
                        root, "record", now=NOW, id=qid, result="review",
                        review="review.md", conclusions={"1": "review_pass"},
                        bases=bases,
                    )
                    self.assertEqual(code, 2, result)
                    self.assertEqual(result["details"]["cause_key"], "question_review_invalid")
                    self.assertIn("依据", result["error"])

    def test_complete_receipt_records_bases_sha_and_remains_listable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created = question_batch(root, "new", now=NOW, sheet=sheet())
            self.assertEqual(code, 0, created)
            qid = created["item"]["id"]
            receipt = root / "review.md"
            receipt.write_bytes("设计复核回执\n".encode("utf-8"))
            bases = valid_basis()
            code, result = question_batch(
                root, "record", now=NOW, id=qid, result="review",
                review="review.md", conclusions={"1": "通过"}, bases=bases,
            )
            self.assertEqual(code, 0, result)
            review = result["item"]["review"]
            self.assertEqual(review["conclusions"], {"1": "review_pass"})
            self.assertEqual(review["bases"], bases)
            self.assertEqual(review["sha256"], hashlib.sha256(receipt.read_bytes()).hexdigest())
            code, listed = question_batch(root, "list", now=NOW)
            self.assertEqual(code, 0, listed)
            self.assertEqual(listed["items"][0]["review"]["bases"], bases)

    def test_stored_new_receipt_missing_bases_is_rejected_on_read(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created = question_batch(root, "new", now=NOW, sheet=sheet())
            self.assertEqual(code, 0, created)
            path = root / ".governance" / "pending-questions.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["items"][0]["review"] = {
                "round": 1,
                "path": "review.md",
                "sha256": "0" * 64,
                "conclusions": {"1": "review_pass"},
                "bases": {"1": {"decision": "", "internal_terms": []}},
            }
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            code, result = question_batch(root, "list", now=NOW)
            self.assertEqual(code, 2)
            self.assertEqual(result["details"]["cause_key"], "question_file_invalid")

    def test_legacy_receipts_in_ledger_stay_listable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created = question_batch(root, "new", now=NOW, sheet=sheet())
            self.assertEqual(code, 0, created)
            path = root / ".governance" / "pending-questions.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["items"][0]["review"] = {
                "round": 1,
                "path": "review.md",
                "sha256": "0" * 64,
                "conclusions": {"1": "review_pass"},
            }
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            code, listed = question_batch(root, "list", now=NOW)
            self.assertEqual(code, 0, listed)
            self.assertEqual(listed["items"][0]["review"]["conclusions"], {"1": "review_pass"})


class CliReceiptBasesTests(unittest.TestCase):
    def test_cli_bases_file_persists_and_list_reads_it_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created, err = run_cli(
                root, "new", input_bytes=json.dumps(sheet(), ensure_ascii=False).encode("utf-8")
            )
            self.assertEqual(code, 0, (created, err))
            qid = created["item"]["id"]
            receipt = root / "review.md"
            receipt.write_text("设计复核回执\n", encoding="utf-8")
            bases = valid_basis()
            (root / "bases.json").write_text(
                json.dumps(bases, ensure_ascii=False), encoding="utf-8"
            )
            code, result, err = run_cli(
                root, "record", "review", "--id", qid, "--review", "review.md",
                "--conclusion", "1=通过", "--bases", "bases.json",
            )
            self.assertEqual(code, 0, (result, err))
            review = result["item"]["review"]
            self.assertEqual(review["conclusions"], {"1": "review_pass"})
            self.assertEqual(review["bases"], bases)
            self.assertEqual(
                review["sha256"], hashlib.sha256(receipt.read_bytes()).hexdigest()
            )
            code, listed, err = run_cli(root, "list", "--json")
            self.assertEqual(code, 0, (listed, err))
            self.assertEqual(listed["items"][0]["review"]["bases"], bases)

    def test_cli_bases_json_inline_is_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created, err = run_cli(
                root, "new", input_bytes=json.dumps(sheet(), ensure_ascii=False).encode("utf-8")
            )
            self.assertEqual(code, 0, (created, err))
            qid = created["item"]["id"]
            (root / "review.md").write_text("回执", encoding="utf-8")
            bases = valid_basis()
            code, result, err = run_cli(
                root, "record", "review", "--id", qid, "--review", "review.md",
                "--conclusion", "1=review_pass",
                "--bases-json", json.dumps(bases, ensure_ascii=False),
            )
            self.assertEqual(code, 0, (result, err))
            self.assertEqual(result["item"]["review"]["bases"], bases)

    def test_cli_rejects_missing_malformed_and_multi_question_bases(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created, err = run_cli(
                root, "new",
                input_bytes=json.dumps(two_question_sheet(), ensure_ascii=False).encode("utf-8"),
            )
            self.assertEqual(code, 0, (created, err))
            qid = created["item"]["id"]
            (root / "review.md").write_text("回执", encoding="utf-8")
            cases = (
                (
                    {"1": {"decision": "只覆盖第 1 问", "internal_terms": []}},
                    "question_review_invalid",
                ),
                (
                    {"1": {"decision": "", "internal_terms": []},
                     "2": {"decision": "第 2 问有依据", "internal_terms": []}},
                    "question_review_invalid",
                ),
                (
                    {"1": {"decision": "第 1 问", "internal_terms": "内部叫法"},
                     "2": {"decision": "第 2 问", "internal_terms": []}},
                    "question_review_invalid",
                ),
            )
            for bases, cause in cases:
                with self.subTest(bases=bases):
                    code, result, err = run_cli(
                        root, "record", "review", "--id", qid, "--review", "review.md",
                        "--conclusion", "1=通过", "--conclusion", "2=通过",
                        "--bases-json", json.dumps(bases, ensure_ascii=False),
                    )
                    self.assertEqual(code, 2, (result, err))
                    self.assertEqual(result["details"]["cause_key"], cause)
            # Non-object and syntactically broken input fail at the CLI input face.
            for raw in ("[]", "{"):
                with self.subTest(raw=raw):
                    code, result, err = run_cli(
                        root, "record", "review", "--id", qid, "--review", "review.md",
                        "--conclusion", "1=通过", "--conclusion", "2=通过",
                        "--bases-json", raw,
                    )
                    self.assertEqual(code, 2, (result, err))
                    self.assertEqual(result["details"]["cause_key"], "question_input_invalid")

    def test_cli_old_call_without_bases_is_still_cancelled(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, created, err = run_cli(
                root, "new", input_bytes=json.dumps(sheet(), ensure_ascii=False).encode("utf-8")
            )
            self.assertEqual(code, 0, (created, err))
            qid = created["item"]["id"]
            code, result, err = run_cli(
                root, "record", "review", "--id", qid, "--review", "review.md",
                "--conclusion", "1=通过",
            )
            self.assertEqual(code, 2, (result, err))
            self.assertEqual(result["details"]["cause_key"], "question_review_cancelled")
            self.assertIn("逐问复核已取消（DEC-640）；请直接 ask", result["error"])


class OptionScanAssessmentTests(unittest.TestCase):
    def test_skill_documents_receipt_bases_and_the_no_expansion_decision(self):
        skill = (ROOT / "skills/design-review/SKILL.md").read_text(encoding="utf-8")
        for required in (
            "提问登记的设计复核回执",
            "去掉术语后这一问定的是什么",
            "需要内部背景才能懂的词句",
            "缺任一项依据的回执不能记为通过",
            "既有",
            "仍可读",
            "选项标签与说明不纳入技术判断词的扫描面",
            "guarantee=self_only",
        ):
            with self.subTest(required=required):
                self.assertIn(required, skill)
        # The cancelled review section stays gone (DEC-640/FIX-708).
        for removed in ("提问单复核", "只看六件事", "复核回执逐问写明"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, skill)

    def test_option_labels_and_descriptions_remain_outside_rule_four(self):
        # DEC-599 (3) stays in force: the assessment chose the per-question
        # receipt basis instead of scanning options with the closed list.
        draft = sheet()
        draft["questions"][0]["options"][1] = {
            "label": "技术路线推荐",
            "description": "得到：按建议推进；失去：没有别的备选",
        }
        result = review_registration(draft)
        self.assertEqual([], result["issues"])
        self.assertFalse(any("技术判断用词" in issue for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
