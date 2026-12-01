"""Domain contracts for S36 question drafts and the project-local pending register."""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from question_batch import question_batch
from question_shapes import build_sheet, check_sheet


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.path = self.gov / "pending-questions.json"
        self.date = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)

    def run_op(self, op, **params):
        return question_batch(self.root, op, now=self.date, **params)

    def ok(self, op, **params):
        rc, result = self.run_op(op, **params)
        self.assertEqual(rc, 0, result)
        return result

    def refuse(self, op, **params):
        def snapshot():
            return {
                p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")
            }

        before = snapshot()
        code, result = self.run_op(op, **params)
        self.assertEqual(code, 2, result)
        self.assertEqual(before, snapshot())
        self.assertIn("cause_key", result["details"])
        return result

    def draft(self, shape="F-01", source="fixed", ref="sample"):
        sheet = build_sheet(shape, refs={"unit": ref})
        sheet["source"] = source
        if source == "ad_hoc":
            sheet["shape"] = None
            for question in sheet["questions"]:
                if question["declarations"]["in_scope"] == "not_applicable":
                    question["declarations"]["in_scope"] = False
        return sheet

    def new(self, sheet, **kwargs):
        return self.ok("new", sheet=sheet, **kwargs)["item"]["id"]

    def test_eight_shapes_and_recommendation_variations(self):
        for n in range(1, 9):
            key = f"F-{n:02}"
            with self.subTest(shape=key):
                sheet = build_sheet(key)
                self.assertEqual(check_sheet(sheet), [])
        sheet = build_sheet("F-02", display_name="结算页重构", refs={"id": "FIX-568"})
        a, b = sheet["questions"]
        self.assertEqual(a["question"], "「结算页重构」经多轮复审仍未通过，下一步怎么走？")
        self.assertEqual(len(a["options"]), 4)
        self.assertEqual(len(b["options"]), 2)
        self.assertTrue(build_sheet("F-02")["questions"][0]["question"].startswith("这项工作"))
        a["recommended"] = a["options"][1]["label"]
        self.assertEqual(check_sheet(sheet), [])

    def test_source_fields_language_and_provisional_rules(self):
        good = self.draft()
        for change in (
            lambda s: s.update(shape="F-09"),
            lambda s: s["questions"].extend(s["questions"] * 3),
            lambda s: s["questions"][0].update(category="technical"),
            lambda s: s["questions"][0].update(no_answer="wait"),
            lambda s: s["questions"][0].update(recommended=None, recommendation_reason=None),
            lambda s: s["questions"][0]["options"][0].update(description="只有一个好处"),
            lambda s: s["questions"][0]["declarations"].update(in_scope=False),
        ):
            s = copy.deepcopy(good)
            change(s)
            self.refuse("new", sheet=s)
        for category in ["irreversible", "risk", "authorization", "what"]:
            s = self.draft(source="ad_hoc")
            q = s["questions"][0]
            q.update(category=category, no_answer="proceed_by_recommendation")
            q["declarations"] = {
                "reversible": True,
                "in_scope": category not in ("what", "authorization"),
            }
            self.refuse("new", sheet=s)
        for where, term in (
            ("header", "把FIX-568并进S13b的工单"),
            ("question", "请读plan-tracker.md文件"),
            ("label", "您接受R2吗"),
            ("description", "重钉"),
        ):
            s = self.draft()
            q = s["questions"][0]
            d = q if where in ("header", "question") else q["options"][0]
            d[where] = d[where] + term
            self.assertTrue(check_sheet(s), (where, term))
        self.assertFalse(self.path.exists())

    def test_open_facts_and_frozen_allow_list(self):
        sheet = self.draft(source="ad_hoc")
        q = sheet["questions"][0]
        q.update(
            open=True,
            question="请提供结算当天的材料",
            options=[],
            gain="不适用",
            loss="不适用",
            recommended=None,
            recommendation_reason=None,
            no_answer="wait",
        )
        self.assertEqual(check_sheet(sheet), [])
        q["gain"] = "unknown"
        self.assertTrue(check_sheet(sheet))
        sheet = self.draft()
        sheet["questions"][0]["header"] = "使用app-suite吗"
        self.refuse("new", sheet=sheet)
        item = self.new(sheet, allowed_terms=["app-suite"])
        sheet["questions"][0]["question"] = "改后的草稿"
        self.refuse("ask", ids=[item], allowed_terms=["new-suite"])
        asked = self.ok("ask", ids=[item])
        self.assertNotEqual(asked["questions"][0]["question"], "改后的草稿")

    def test_review_is_per_item_and_per_question_with_atomic_batch(self):
        self.root.joinpath("opinion.md").write_text("Reviewed the words and tradeoffs.", encoding="utf-8")
        fixed = self.new(self.draft("F-03", "navigation"))
        adhoc = self.draft("F-02", "ad_hoc")
        item = self.new(adhoc)
        self.refuse("ask", ids=[fixed, item])
        self.refuse("record", id=item, result="review", review="opinion.md", conclusions={1: "通过"})
        checked = self.ok(
            "record", id=item, result="review", review="opinion.md", conclusions={1: "通过", 2: "需修改"}
        )["item"]
        self.assertEqual(
            checked["review"]["sha256"],
            hashlib.sha256((self.root / "opinion.md").read_bytes()).hexdigest(),
        )
        self.assertIn("2", str(self.refuse("ask", ids=[fixed, item])))
        self.ok("revise", id=item, sheet=adhoc, allowed_terms=["名词"])
        self.refuse("ask", ids=[item])
        self.ok(
            "record", id=item, result="review", review="opinion.md", conclusions={1: "通过", 2: "通过"}
        )
        self.ok("ask", ids=[fixed, item])

    def test_duplicates_checksum_results_and_ghost(self):
        sheet = self.draft("F-02")
        item = self.new(sheet, blocking=True)
        self.assertIn(item, str(self.refuse("new", sheet=sheet)))
        self.ok("ask", ids=[item])
        self.date += timedelta(minutes=31)
        observed = self.ok("list")["items"][0]
        self.assertTrue(observed["ghost"] and observed["blocking"])
        self.ok("record", id=item, result="not_sent")
        self.assertEqual(self.ok("list")["items"][0]["unanswered_count"], 0)
        self.ok("ask", ids=[item])
        self.ok("record", id=item, result="unanswered", raw_reply="  关闭了\n")
        self.ok("ask", ids=[item])
        self.ok("record", id=item, result="unanswered", raw_reply="")
        self.refuse("ask", ids=[item])
        self.ok("ask", ids=[item], user_requested=True)
        answers = {1: "您介入定方向", 2: "不接受"}
        item_result = self.ok(
            "record", id=item, result="answered", answers=answers, raw_reply=" 答复原文\n"
        )["item"]
        self.assertEqual(item_result["state"], "answered")
        self.assertEqual(item_result["raw_reply"], " 答复原文\n")
        self.refuse("ask", ids=[item])
        reg = json.loads(self.path.read_bytes())
        reg["items"][0]["questions"][0]["question"] += "多的一句"
        self.path.write_text(json.dumps(reg), encoding="utf-8")
        self.refuse("ask", ids=[item])

    def test_two_real_conflicts_escalate_without_selecting_a_direction(self):
        item = self.new(build_sheet("F-02"))
        for pick, risk in [("您介入定方向", "接受降级"), ("按降级收下、不再返工", "不接受")]:
            self.ok("ask", ids=[item])
            v = self.ok(
                "record",
                id=item,
                result="answered",
                answers={1: pick, 2: risk},
                raw_reply=pick + " " + risk,
            )["item"]
            self.assertEqual(v["state"], "asked")
            self.assertEqual(v["last_result"], "conflicting")
        self.assertIn("Architect", str(self.refuse("ask", ids=[item], user_requested=True)))

    def test_handling_host_errors_and_assumptions(self):
        item = self.new(self.draft())
        self.ok("ask", ids=[item])
        self.ok("record", id=item, result="unanswered", error="连接中断", raw_reply=" 失败一 ")
        self.ok("ask", ids=[item])
        r = self.ok("record", id=item, result="unanswered", error="连接中断", raw_reply=" 失败二 ")[
            "item"
        ]
        self.assertEqual(r["last_result"], "host_cannot_ask")
        self.assertEqual(r["unanswered_count"], 2)
        bad = {k: "too short" for k in ("assumption", "basis", "reversibility", "validation", "rollback")}
        self.refuse("record", id=item, result="provisional", assumption=bad)
        valid = {k: "This is a concrete scoped observation for " + k for k in bad}
        p = self.ok("record", id=item, result="provisional", assumption=valid, decision="DEC-777")["item"]
        self.assertEqual(p["assumption"], valid)
        self.assertEqual(p["link"], {"type": "decision", "id": "DEC-777"})
        self.ok("record", id=item, result="ratified", raw_reply=" 可按此继续 ")
        self.refuse("record", id=item, result="withdrawn")

    def test_zero_write_on_invalid_receipt_and_storage_failure(self):
        item = self.new(self.draft(source="ad_hoc"))
        self.refuse("record", id=item, result="review", review="../outside.md", conclusions={1: "通过"})
        with patch("question_batch._atomic_write_bytes", side_effect=OSError("disk unavailable")):
            self.refuse("new", sheet=self.draft(ref="another"))

    def test_mixed_host_reply_is_atomic_and_keeps_verbatim_answers(self):
        first = self.new(self.draft())
        second = self.new(self.draft("F-03", "navigation"))
        self.ok("ask", ids=[first, second])
        raw = "  按现状收下，还有一句自填。\n第二问没有答。\r\n"
        selection = {"selected": "按现状收下", "free_text": "  还有一句自填。"}
        received = [
            {"id": first, "result": "answered", "answers": {"1": selection}},
            {"id": second, "result": "unanswered"},
        ]
        bad = copy.deepcopy(received)
        bad[1].update(result="answered", answers={2: "编号不在这一问内"})
        self.refuse("record", records=bad, raw_reply=raw)
        rows = self.ok("record", records=received, raw_reply=raw)["items"]
        self.assertEqual([row["raw_reply"] for row in rows], [raw, raw])
        self.assertEqual(rows[0]["answers"]["1"], selection)
        self.assertEqual((rows[1]["state"], rows[1]["unanswered_count"]), ("asked", 1))
        self.assertEqual(
            self.ok("record", id=second, result="answered", raw_reply="后来在正文里明确拒绝")["item"][
                "state"
            ],
            "answered",
        )
        self.refuse("record", records=received, raw_reply=raw)

    def test_reviewer_return_withdrawal_revision_and_second_round_escalation(self):
        receipt = self.root / "review.md"
        receipt.write_text("Reviewed the scope.", encoding="utf-8")
        sheet = self.draft("F-02", "ad_hoc")
        qid = self.new(sheet, blocking=True)
        self.ok(
            "record",
            id=qid,
            result="review",
            review="review.md",
            conclusions={1: "属技术取法", 2: "需修改"},
        )
        self.refuse("ask", ids=[qid])
        self.refuse("revise", id=qid, sheet=sheet)
        revised = copy.deepcopy(sheet)
        revised["questions"].pop(0)
        revised["questions"][0]["header"] = "由app-suite决定"
        changed = self.ok("revise", id=qid, sheet=revised, allowed_terms=["app-suite"])
        self.assertEqual(changed["review_sheet"]["allowed_terms"], ["app-suite"])
        self.assertIsNone(changed["item"]["review"])
        self.ok("record", id=qid, result="review", review="review.md", conclusions={1: "需修改"})
        self.assertIn("Architect", str(self.refuse("ask", ids=[qid])))
        self.refuse("revise", id=qid, sheet=revised)
        self.assertTrue(self.ok("list", state="registered")["items"][0]["blocking"])
        self.ok("record", id=qid, result="withdrawn")

    def test_pure_checks_selection_language_and_open_input(self):
        sheet = self.draft()
        q = sheet["questions"][0]
        for text in (
            "把ＦＩＸ－５６８给您",
            "把FI\u200bX-568给您",
            "先读**S13b**",
            "请看配置.yml",
            "按--help",
        ):
            with self.subTest(text=text):
                q["header"] = text
                self.refuse("check", sheet=sheet)
        q["header"] = "在0.102.1使用app-suite"
        self.refuse("check", sheet=sheet, allowed_terms=["app"])
        self.ok("check", sheet=sheet, allowed_terms=["app-suite"])
        q.update(gain="能继续本地提交", loss="修改需要新一轮")
        for option in q["options"]:
            option["description"] = "请按您要的结果选择"
        self.ok("check", sheet=sheet, allowed_terms=["app-suite"])
        self.assertFalse(self.path.exists())

    def test_checked_receipt_bound_to_actual_bytes_and_list_order(self):
        late = self.new(self.draft(source="ad_hoc", ref="later"), blocking=True)
        self.date -= timedelta(days=1)
        early = self.new(self.draft(ref="earlier"))
        self.assertEqual([i["id"] for i in self.ok("list")["items"]], [early, late])
        receipt = self.root / "review.md"
        receipt.write_bytes(b"first opinion")
        self.ok("record", id=late, result="review", review=receipt.name, conclusions={1: "通过"})
        receipt.write_bytes(b"different opinion")
        self.refuse("ask", ids=[early, late])
        receipt.write_bytes(b"first opinion")
        self.ok("ask", ids=[early, late])

    def test_host_marker_and_all_assumption_fields_before_progress(self):
        must_wait = self.new(self.draft("F-06"))
        self.ok("ask", ids=[must_wait])
        self.refuse(
            "record", id=must_wait, result="host_cannot_ask", raw_reply="GOV_ASK_USER_HEADLESS_NEXT"
        )
        row = self.ok(
            "record", id=must_wait, result="host_cannot_ask", raw_reply="GOV_ASK_USER_HEADLESS"
        )["item"]
        self.assertEqual((row["state"], row["unanswered_count"]), ("parked", 1))
        valid = {
            k: "A concrete scoped record with verification for " + k
            for k in ("assumption", "basis", "reversibility", "validation", "rollback")
        }
        self.refuse("record", id=must_wait, result="provisional", assumption=valid)
        disposable = self.new(self.draft())
        for field in valid:
            for invalid in (" omitted", "   eleven   ", "具体依据随后待补给出足够字数"):
                record = dict(valid)
                if invalid == " omitted":
                    record.pop(field)
                else:
                    record[field] = invalid
                with self.subTest(field=field, invalid=invalid):
                    self.refuse("record", id=disposable, result="provisional", assumption=record)
        row = self.ok("record", id=disposable, result="provisional", assumption=valid)["item"]
        self.assertEqual(row["link"], {"type": "assumption", "id": disposable})
        self.assertEqual(row["assumption"], valid)

    def test_conflict_reask_names_both_choices(self):
        qid = self.new(self.draft("F-02"))
        self.ok("ask", ids=[qid])
        answers = {"1": "拆小后重做并重新送审", "2": "接受降级"}
        self.ok("record", id=qid, result="answered", answers=answers, raw_reply="原文两问相抵")
        issue = self.ok("ask", ids=[qid])["conflicts"][0]
        self.assertEqual(issue["answers"], answers)
        self.assertIn("相抵", issue["explanation"])

    def test_approved_names_cannot_be_assembled_into_an_unapproved_file_or_path(self):
        for index, (text, terms, allowed) in enumerate(
            (
                ("请改用「acme-router」！", ["acme-router"], True),
                ("请用acme-router.md文件", ["acme-router"], False),
                ("请用acme-router.md文件", ["acme-router.md"], True),
                ("请用 acme-router/old/review.md。", ["acme-router", "old", "review.md"], False),
                ("请用 acme-router/old/review.md。", ["acme-router/old", "review.md"], False),
                ("请用 acme-router/old/review.md。", ["old/review.md"], False),
                ("请用「acme-router/old/review.md」。", ["acme-router/old/review.md"], True),
                ("请读 review.md.bak。", ["review.md"], False),
                ("请读 review.md. 然后确认。", ["review.md"], True),
            )
        ):
            with self.subTest(text=text, terms=terms):
                sheet = self.draft(ref=str(index))
                sheet["questions"][0]["question"] = text
                if allowed:
                    self.ok("check", sheet=sheet, allowed_terms=terms)
                    qid = self.new(sheet, allowed_terms=terms)
                    self.assertEqual(self.ok("ask", ids=[qid])["questions"][0]["question"], text)
                else:
                    self.refuse("check", sheet=sheet, allowed_terms=terms)
                    self.refuse("new", sheet=sheet, allowed_terms=terms)

    def test_f02_dispositions_use_selected_options_from_the_frozen_wording(self):
        for direction, risk, conflicts in ((0, 0, True), (2, 1, True), (0, 1, False), (2, 0, False)):
            with self.subTest(direction=direction, risk=risk):
                sheet = self.draft("F-02", ref=f"{direction}/{risk}")
                first, second = sheet["questions"]
                first["options"][0]["label"] = "请您决定调整方向"
                first["options"][2]["label"] = "接受降低要求的交付，不再返工"
                second["options"][0]["label"] = "同意降低要求"
                second["options"][1]["label"] = "不同意降低要求"
                second["recommended"] = second["options"][1]["label"]
                qid = self.new(sheet)
                sent = self.ok("ask", ids=[qid])["questions"]
                answers = {
                    str(i): {"selected": q["options"][n]["label"]}
                    for i, (q, n) in enumerate(zip(sent, (direction, risk)), 1)
                }
                raw = "  " + "，".join(v["selected"] for v in answers.values()) + "\r\n"
                row = self.ok("record", id=qid, result="answered", answers=answers, raw_reply=raw)["item"]
                self.assertEqual(row["raw_reply"], raw)
                self.assertEqual(
                    (row["state"], row["conflict_count"]), ("asked", 1) if conflicts else ("answered", 0)
                )
                if conflicts:
                    self.assertFalse(row["answers"])
                    self.assertEqual(self.ok("ask", ids=[qid])["conflicts"][0]["answers"], answers)
                    self.ok("record", id=qid, result="answered", answers=answers, raw_reply=raw)
                    self.assertIn("Architect", str(self.refuse("ask", ids=[qid])))

    def test_f02_frozen_choices_and_free_text_are_distinct(self):
        sheet = self.draft("F-02")
        # The actual, previously supported labels still identify their choices after a move.
        first = sheet["questions"][0]["options"]
        first[0], first[2] = first[2], first[0]
        qid = self.new(sheet)
        sent = self.ok("ask", ids=[qid])["questions"]
        risk = sent[1]["options"][1]["label"]
        raw = "保留原话，不认作已给定选项。"
        self.refuse(
            "record",
            id=qid,
            result="answered",
            raw_reply=raw,
            answers={1: {"selected": "不是送出的选项"}, 2: {"selected": risk}},
        )
        coherent = self.ok(
            "record",
            id=qid,
            result="answered",
            raw_reply=raw,
            answers={1: {"free_text": raw}, 2: {"selected": risk}},
        )["item"]
        self.assertEqual(coherent["answers"]["1"], {"free_text": raw})
        self.assertEqual(coherent["state"], "answered")
        cloned = self.draft("F-02", ref="reordered")
        cloned["questions"][0]["options"] = first
        qid = self.new(cloned)
        self.ok("ask", ids=[qid])
        row = self.ok(
            "record",
            id=qid,
            result="answered",
            raw_reply="保留原答复",
            answers={1: first[0]["label"], 2: risk},
        )["item"]
        self.assertEqual((row["state"], row["conflict_count"]), ("asked", 1))


class QuestionBatchCliTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)

    def call(self, *args, input_bytes=None, expect=0):
        import subprocess

        def governance_state():
            return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                    for p in (self.root / ".governance").rglob("*")}

        before = governance_state()
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
               "--project-root", str(self.root), "question-batch", *args]
        process = subprocess.run(cmd, input=input_bytes, capture_output=True)
        self.assertEqual(process.returncode, expect, (process.stdout, process.stderr))
        if expect or args[0] in ("list", "check"):
            self.assertEqual(governance_state(), before)
        return json.loads(process.stdout) if process.stdout and "--help" not in args else None

    def test_public_draft_file_stdin_and_ask_use_the_same_frozen_sheet(self):
        draft = build_sheet("F-02", display_name="支付页", refs={"unit": "invoice"})
        raw = json.dumps(draft, ensure_ascii=False).encode("utf-8")
        self.assertEqual(self.call("check", input_bytes=raw)["issues"], [])
        invalid = self.call("check", input_bytes=b'{"questions": [], "questions": []}', expect=2)
        self.assertEqual(invalid["details"]["cause_key"], "question_input_invalid")
        self.assertFalse((self.root / ".governance").exists())
        source = self.root / "draft.json"
        source.write_bytes(raw)
        qid = self.call("new", "--sheet", source.name, "--blocking")["item"]["id"]
        source.write_bytes(b"{}")
        self.call("ask", "--id", qid, "--allow-term", "new-name", expect=2)
        issued = self.call("ask", "--id", qid)
        self.assertEqual(issued["questions"], draft["questions"])
        reply = "确认\r\n保留这段答复\n"
        (self.root / "reply.txt").write_bytes(reply.encode())
        answers = {"1": draft["questions"][0]["options"][0]["label"],
                   "2": draft["questions"][1]["options"][1]["label"]}
        (self.root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        final = self.call("record", "answered", "--id", qid, "--raw-reply-file", "reply.txt",
                          "--answers", "answers.json")["item"]
        self.assertEqual((final["state"], final["raw_reply"], final["answers"]), ("answered", reply, answers))
        self.assertEqual(self.call("list", "--json", "--state", "answered")["items"][0]["id"], qid)

    def test_every_review_conclusion_must_be_unique_and_bound_to_a_receipt(self):
        draft = build_sheet("F-02", refs={})
        draft.update(shape=None, source="ad_hoc")
        for question in draft["questions"]:
            question["declarations"]["in_scope"] = False
        qid = self.call("new", input_bytes=json.dumps(draft).encode())["item"]["id"]
        self.call("ask", "--id", qid, expect=2)
        (self.root / "review.md").write_text("逐问复核", encoding="utf-8")
        review = ("record", "review", "--id", qid, "--review", "review.md")
        self.call(*review, "--conclusion", "1=通过", "--conclusion", "1=通过", expect=2)
        saved = self.call(*review, "--conclusion", "1=通过", "--conclusion", "2=需修改")
        self.assertEqual(set(saved["item"]["review"]["conclusions"]), {"1", "2"})
        self.call("ask", "--id", qid, expect=2)
