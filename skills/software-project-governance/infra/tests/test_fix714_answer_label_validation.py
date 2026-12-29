"""FIX-714: a selected answer label must be one of the frozen sent options.

The F-02 conflict matcher was the only place validating that a selected label
belongs to the sent options.  After FIX-690 deleted that shape and matcher the
check was gone for every shape.  This suite pins the generalized validation on
all seven live fixed shapes and ad-hoc sheets, keeps free-text/raw-reply and
legacy register readings unchanged, and checks that a refusal leaves no write.
"""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from question_batch import question_batch
from question_shapes import FIXED_SHAPES, build_sheet


def why_user(count=1):
    return {
        str(index): {
            "criterion": "what",
            "consequence": "这一问会影响您最终看到的交付结果。",
        }
        for index in range(1, count + 1)
    }


def fingerprint(questions):
    raw = json.dumps(
        questions,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def retired_f02_questions():
    return [
        {
            "category": "what",
            "header": "下一步",
            "question": "下一步怎么走？",
            "options": [
                {
                    "label": "您介入定方向",
                    "description": "得到：按您的判断改；失去：要占您的时间",
                },
                {
                    "label": "撤回这项工作",
                    "description": "得到：不再投入；失去：这项成果没有",
                },
            ],
            "no_answer": "wait",
            "recommended": None,
            "recommendation_reason": "按当前情况给出建议。",
            "declarations": {"reversible": False, "in_scope": "not_applicable"},
        },
        {
            "category": "risk",
            "header": "收不收下",
            "question": "要不要照样收下这次改动？",
            "options": [
                {
                    "label": "接受降级",
                    "description": "得到：省下返工时间；失去：没有独立审查通过的记录",
                },
                {
                    "label": "不接受",
                    "description": "得到：保留返工后通过的机会；失去：要再花时间",
                },
            ],
            "no_answer": "wait",
            "recommended": "不接受",
            "recommendation_reason": None,
            "declarations": {"reversible": False, "in_scope": "not_applicable"},
        },
    ]


class AnswerLabelValidationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".governance").mkdir()
        self.path = self.root / ".governance" / "pending-questions.json"
        self.now = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)

    def tree(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def run_op(self, op, **params):
        return question_batch(self.root, op, now=self.now, **params)

    def ok(self, op, **params):
        code, result = self.run_op(op, **params)
        self.assertEqual(code, 0, result)
        return result

    def refuse(self, op, **params):
        before = self.tree()
        code, result = self.run_op(op, **params)
        self.assertEqual(code, 2, result)
        self.assertIn("cause_key", result["details"])
        self.assertEqual(before, self.tree())
        return result

    def row(self, qid):
        return {item["id"]: item for item in self.ok("list")["items"]}[qid]

    def sheet(self, shape, ref):
        sheet = build_sheet(shape, refs={"case": ref})
        sheet["why_user"] = why_user(len(sheet["questions"]))
        return sheet

    def asked_item(self, shape, ref):
        qid = self.ok("new", sheet=self.sheet(shape, ref))["item"]["id"]
        asked = self.ok("ask", ids=[qid])
        return qid, asked["questions"]

    def test_each_fixed_shape_accepts_sent_label_and_refuses_unoffered_label(self):
        self.assertEqual(
            sorted(FIXED_SHAPES),
            ["F-01", "F-03", "F-04", "F-05", "F-06", "F-07", "F-08"],
        )
        for shape in sorted(FIXED_SHAPES):
            with self.subTest(shape=shape, case="positive"):
                qid, questions = self.asked_item(shape, f"{shape}-positive")
                label = questions[0]["options"][0]["label"]
                answers = {"1": {"selected": label}}
                result = self.ok(
                    "record",
                    id=qid,
                    result="answered",
                    raw_reply="原始答复",
                    answers=answers,
                )["item"]
                self.assertEqual(result["state"], "answered")
                self.assertEqual(result["answers"], answers)
                self.assertEqual(self.row(qid)["answers"], answers)
            with self.subTest(shape=shape, case="negative"):
                qid, questions = self.asked_item(shape, f"{shape}-negative")
                offered = [option["label"] for option in questions[0]["options"]]
                rejected = self.refuse(
                    "record",
                    id=qid,
                    result="answered",
                    raw_reply="原始答复",
                    answers={"1": {"selected": "不是这个形状送出的选项"}},
                )
                self.assertEqual(
                    rejected["details"]["cause_key"], "question_answers_invalid"
                )
                for phrase in ("送出的选项", "自填"):
                    self.assertIn(phrase, rejected["error"])
                self.assertTrue(rejected["remedy"])
                row = self.row(qid)
                self.assertEqual(
                    (row["state"], row["awaiting_result"], row["answers"]),
                    ("asked", True, {}),
                )
                self.assertTrue(offered)

    def test_free_text_and_plain_string_answers_keep_existing_convention(self):
        for shape in sorted(FIXED_SHAPES):
            with self.subTest(shape=shape, case="free_text"):
                qid, _ = self.asked_item(shape, f"{shape}-free")
                answers = {"1": {"free_text": "自填原文，不是任何一个选项。"}}
                result = self.ok(
                    "record",
                    id=qid,
                    result="answered",
                    raw_reply="原始答复",
                    answers=answers,
                )["item"]
                self.assertEqual((result["state"], result["answers"]), ("answered", answers))
            with self.subTest(shape=shape, case="free_text_with_selected"):
                # Existing convention: free_text conveys the reply without
                # selecting any predefined direction, so selected is ignored.
                qid, _ = self.asked_item(shape, f"{shape}-both")
                answers = {
                    "1": {
                        "selected": "不是送出的选项",
                        "free_text": "自填原文保留。",
                    }
                }
                result = self.ok(
                    "record",
                    id=qid,
                    result="answered",
                    raw_reply="原始答复",
                    answers=answers,
                )["item"]
                self.assertEqual((result["state"], result["answers"]), ("answered", answers))
            with self.subTest(shape=shape, case="plain_option_label"):
                qid, questions = self.asked_item(shape, f"{shape}-plain")
                label = questions[0]["options"][0]["label"]
                result = self.ok(
                    "record",
                    id=qid,
                    result="answered",
                    raw_reply=label,
                    answers={"1": label},
                )["item"]
                self.assertEqual(result["answers"], {"1": label})
            with self.subTest(shape=shape, case="raw_reply_fallback"):
                qid, _ = self.asked_item(shape, f"{shape}-raw")
                raw = "  用户直接写的答复，不点任何选项。\n"
                result = self.ok(
                    "record", id=qid, result="answered", raw_reply=raw
                )["item"]
                self.assertEqual(
                    (result["state"], result["answers"]), ("answered", {"1": raw})
                )

    def test_ad_hoc_options_come_from_registration_not_live_shape_template(self):
        sheet = self.sheet("F-01", "ad-hoc")
        sheet["source"] = "ad_hoc"
        sheet["shape"] = None
        question = sheet["questions"][0]
        question["options"] = [
            {"label": "甲方案", "description": "得到：甲结果；失去：乙结果"},
            {"label": "乙方案", "description": "得到：乙结果；失去：甲结果"},
        ]
        question["recommended"] = "甲方案"
        qid = self.ok("new", sheet=sheet)["item"]["id"]
        self.ok("ask", ids=[qid])
        live_label = FIXED_SHAPES["F-01"]["questions"][0]["options"][0]["label"]
        rejected = self.refuse(
            "record",
            id=qid,
            result="answered",
            raw_reply="原始答复",
            answers={"1": {"selected": live_label}},
        )
        self.assertEqual(rejected["details"]["cause_key"], "question_answers_invalid")
        result = self.ok(
            "record",
            id=qid,
            result="answered",
            raw_reply="原始答复",
            answers={"1": {"selected": "甲方案"}},
        )["item"]
        self.assertEqual(result["answers"], {"1": {"selected": "甲方案"}})

    def test_duplicate_option_labels_cannot_be_selected_uniquely(self):
        sheet = self.sheet("F-01", "duplicate")
        sheet["source"] = "ad_hoc"
        sheet["shape"] = None
        question = sheet["questions"][0]
        question["options"] = [
            {"label": "重复选项", "description": "得到：甲结果；失去：乙结果"},
            {"label": "重复选项", "description": "得到：乙结果；失去：甲结果"},
        ]
        question["recommended"] = "重复选项"
        qid = self.ok("new", sheet=sheet)["item"]["id"]
        self.ok("ask", ids=[qid])
        rejected = self.refuse(
            "record",
            id=qid,
            result="answered",
            raw_reply="原始答复",
            answers={"1": {"selected": "重复选项"}},
        )
        self.assertEqual(rejected["details"]["cause_key"], "question_answers_invalid")
        self.assertIn("重复标签", rejected["error"])

    def test_batch_record_refusal_leaves_no_partial_write(self):
        first = self.ok("new", sheet=self.sheet("F-01", "batch-first"))["item"]["id"]
        second = self.ok("new", sheet=self.sheet("F-01", "batch-second"))["item"]["id"]
        self.ok("ask", ids=[first, second])
        records = [
            {
                "id": first,
                "result": "answered",
                "answers": {"1": {"selected": "按现状收下"}},
            },
            {
                "id": second,
                "result": "answered",
                "answers": {"1": {"selected": "不是送出的选项"}},
            },
        ]
        rejected = self.refuse(
            "record", records=records, raw_reply="同一份宿主原文"
        )
        self.assertEqual(rejected["details"]["cause_key"], "question_answers_invalid")
        self.assertEqual(self.row(first)["state"], "asked")
        self.assertEqual(self.row(second)["state"], "asked")

    def test_legacy_register_answers_read_unchanged_without_revalidation(self):
        f01 = copy.deepcopy(FIXED_SHAPES["F-01"]["questions"])
        f02 = retired_f02_questions()
        history = [
            {
                "at": "2026-12-15T08:32:00+00:00",
                "result": "answered",
                "raw_reply": "已答复",
            }
        ]

        def old_item(qid, shape, questions, answers, refs):
            return {
                "id": qid,
                "source": "fixed",
                "shape": shape,
                "questions": questions,
                "refs": refs,
                "registered_at": "2026-12-15T08:30:00+00:00",
                "blocking": False,
                "allowed_terms": [],
                "question_sha256": fingerprint(questions),
                "state": "answered",
                "review_round": 1,
                "review": None,
                "unanswered_count": 0,
                "conflict_count": 0,
                "last_asked_at": "2026-12-15T08:31:00+00:00",
                "awaiting_result": False,
                "last_result": "answered",
                "answers": answers,
                "history": history,
                "raw_reply": "已答复",
            }

        items = [
            old_item(
                "Q-0001",
                "F-01",
                copy.deepcopy(f01),
                {"1": "按现状收下"},
                {"legacy": "current-shape"},
            ),
            old_item(
                "Q-0002",
                "F-02",
                copy.deepcopy(f02),
                {"1": "您介入定方向", "2": "不接受"},
                {"legacy": "retired-shape"},
            ),
            old_item(
                "Q-0003",
                "F-01",
                copy.deepcopy(f01),
                {"1": {"selected": "旧清单里未校验的写法"}},
                {"legacy": "pre-validation-other-shape"},
            ),
        ]
        payload = {"schema": "pending-questions/1", "items": items}
        self.path.write_bytes(
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        )
        before = self.path.read_bytes()
        listed = self.ok("list")
        rows = {row["id"]: row for row in listed["items"]}
        self.assertEqual([row["id"] for row in listed["items"]], ["Q-0001", "Q-0002", "Q-0003"])
        self.assertEqual(rows["Q-0001"]["answers"], {"1": "按现状收下"})
        self.assertEqual(
            rows["Q-0002"]["answers"], {"1": "您介入定方向", "2": "不接受"}
        )
        self.assertTrue(rows["Q-0002"].get("shape_retired"))
        self.assertEqual(
            rows["Q-0003"]["answers"], {"1": {"selected": "旧清单里未校验的写法"}}
        )
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
