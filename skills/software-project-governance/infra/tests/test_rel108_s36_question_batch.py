"""Domain contracts for S36 question drafts and the project-local pending register."""

import copy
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
from question_shapes import FIXED_SHAPES, build_sheet, check_sheet


def why_user(count=1):
    # FIX-708 R3: fixed shapes no longer carry preset reasons; every sheet
    # supplies its own why_user and goes through the same machine gate.
    return {
        str(index): {
            "criterion": "what",
            "consequence": "这一问会影响您最终看到的交付结果。",
        }
        for index in range(1, count + 1)
    }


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
        sheet["why_user"] = why_user(len(sheet["questions"]))
        sheet["source"] = source
        if source == "ad_hoc":
            sheet["shape"] = None
            for question in sheet["questions"]:
                if question["declarations"]["in_scope"] == "not_applicable":
                    question["declarations"]["in_scope"] = False
        return sheet

    def new(self, sheet, **kwargs):
        return self.ok("new", sheet=sheet, **kwargs)["item"]["id"]

    def ad_hoc_pair(self, ref="sample"):
        """A two-question ad-hoc sheet.

        FIX-690 K4 (DEC-592 (1); P11): F-02 was the only two-question fixed
        shape; ad-hoc sheets still carry any count, so cases that need two
        questions build their own pair instead of borrowing the deleted shape.
        """
        sheet = self.draft("F-01", "ad_hoc", ref=ref)
        second = copy.deepcopy(sheet["questions"][0])
        second["question"] = "第二件要您定的事是什么？"
        sheet["questions"].append(second)
        sheet["why_user"] = why_user(2)
        return sheet

    def test_escalation_shape_and_conflict_path_are_gone(self):
        # FIX-690 K4 (DEC-592 (1); P11): the fixed shape used for review-limit
        # escalation and its two-question conflict/re-ask handling are deleted.
        self.assertNotIn("F-02", FIXED_SHAPES)
        item = self.new(self.draft())
        asked = self.ok("ask", ids=[item])
        self.assertNotIn("conflicts", asked)
        # K4R review N-1: the domain refuses the removed conflict outcome too.
        refused = self.refuse("record", id=item, result="conflicting", raw_reply="答复")
        self.assertEqual(refused["details"]["cause_key"], "question_state_invalid")
        # K-09: new items keep the transitional field a 0.103.3 reader needs.
        self.assertIn(b'"conflict_count":0', self.path.read_bytes())
        row = self.ok("list")["items"][0]
        self.assertEqual(row.get("conflict_count"), 0)

    def test_seven_shapes_and_recommendation_variations(self):
        # FIX-690 K4 (DEC-592 (1); P11): F-02 was the review-limit escalation
        # shape; the fixed table now has seven shapes and each still passes the
        # structural check unchanged.
        self.assertEqual(sorted(FIXED_SHAPES), ["F-01", "F-03", "F-04", "F-05", "F-06", "F-07", "F-08"])
        for n in (1, 3, 4, 5, 6, 7, 8):
            key = f"F-{n:02}"
            with self.subTest(shape=key):
                sheet = build_sheet(key)
                self.assertEqual(check_sheet(sheet), [])
        # K4R review must-fix 1 (P11): the baseline case also pinned that a
        # fixed-shape draft still passes the structural check after the
        # coordinator fills the recommendation (F-04..F-08 ship no preset).
        varied = build_sheet("F-04")
        first = varied["questions"][0]
        self.assertIsNone(first["recommended"])
        first["recommended"] = first["options"][1]["label"]
        self.assertEqual(check_sheet(varied), [])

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

    def test_all_sheets_ask_directly_without_review(self):
        # FIX-708 R3 (DEC-640/P11): every sheet asks directly; the cancelled
        # per-question review no longer gates ask.
        fixed = self.new(self.draft("F-03", "navigation"))
        adhoc = self.draft("F-04", "ad_hoc")
        item = self.new(adhoc)
        self.ok("revise", id=item, sheet=adhoc, allowed_terms=["名词"])
        self.ok("ask", ids=[fixed, item])
        self.ok("record", id=fixed, result="withdrawn")
        result = self.refuse("ask", ids=[fixed, item])
        self.assertEqual(result["details"]["cause_key"], "question_state_invalid")

    def test_duplicates_checksum_results_and_ghost(self):
        # FIX-690 K4 (DEC-592 (1); P11): F-02 is gone, so this state-machine
        # coverage uses a surviving single-question shape instead.
        sheet = self.draft("F-01")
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
        answers = {1: "按现状收下"}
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

    # FIX-690 K4 (DEC-592 (1); P11): the F-02 conflict/re-ask case
    # (test_two_real_conflicts_escalate_without_selecting_a_direction) was
    # deleted with the shape and the two-question conflict path it guarded.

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

    def test_zero_write_on_cancelled_review_and_storage_failure(self):
        # FIX-708 R3 (DEC-640/P11): the cancelled review path refuses before
        # any write; a storage failure also leaves the register unchanged.
        item = self.new(self.draft(source="ad_hoc"))
        cancelled = self.refuse("record", id=item, result="review", review="../outside.md")
        self.assertEqual(cancelled["details"]["cause_key"], "question_review_cancelled")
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

    def test_revision_and_withdrawal_without_review_rounds(self):
        # FIX-708 R3 (DEC-640/P11): revise is limited to unasked items; the
        # review round neither blocks nor increments.
        sheet = self.ad_hoc_pair("head-removal")
        qid = self.new(sheet, blocking=True)
        revised = copy.deepcopy(sheet)
        revised["questions"].pop(0)
        for index, question in enumerate(revised["questions"], 1):
            revised["why_user"][str(index)] = revised["why_user"].pop(str(index + 1))
        revised["questions"][0]["header"] = "由app-suite决定"
        changed = self.ok("revise", id=qid, sheet=revised, allowed_terms=["app-suite"])
        self.assertEqual(changed["review_sheet"]["allowed_terms"], ["app-suite"])
        self.assertIsNone(changed["item"]["review"])
        self.assertEqual(changed["item"]["review_round"], 1)
        self.ok("ask", ids=[qid])
        self.refuse("revise", id=qid, sheet=revised)
        self.assertTrue(self.ok("list", state="asked")["items"][0]["blocking"])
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
        q["header"] = "在9.8.7使用app-suite"
        self.refuse("check", sheet=sheet, allowed_terms=["app"])
        self.ok("check", sheet=sheet, allowed_terms=["app-suite"])
        q.update(gain="能继续本地提交", loss="修改需要新一轮")
        for option in q["options"]:
            option["description"] = "请按您要的结果选择"
        self.ok("check", sheet=sheet, allowed_terms=["app-suite"])
        self.assertFalse(self.path.exists())

    def test_checked_sheet_bound_to_actual_bytes_and_list_order(self):
        # FIX-708 R3 (DEC-640/P11): list revalidates the frozen bytes; the
        # mutation is caught by _load, not by an unrelated ask-state check.
        late = self.new(self.draft(source="ad_hoc", ref="later"), blocking=True)
        self.date -= timedelta(days=1)
        early = self.new(self.draft(ref="earlier"))
        self.assertEqual([i["id"] for i in self.ok("list")["items"]], [early, late])
        self.ok("ask", ids=[early, late])
        register = json.loads(self.path.read_bytes())
        register["items"][0]["questions"][0]["question"] += "多的一句"
        self.path.write_text(json.dumps(register), encoding="utf-8")
        result = self.refuse("list")
        self.assertEqual(result["details"]["cause_key"], "question_file_invalid")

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

    # FIX-690 K4 (DEC-592 (1); P11): test_conflict_reask_names_both_choices and
    # test_f02_dispositions_use_selected_options_from_the_frozen_wording were
    # deleted with the F-02 conflict signing path they guarded.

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

    # FIX-690 K4 (DEC-592 (1); P11): test_f02_frozen_choices_and_free_text_are_distinct
    # was deleted too. Its "a selected label must match one of the sent options"
    # refusal lived in the F-02 conflict matcher (_agrees_to_downgrade), which is
    # gone; the surviving answer-shape handling (selected/free_text dicts) is
    # still pinned by test_mixed_host_reply_is_atomic_and_keeps_verbatim_answers.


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
        # FIX-690 K4 (DEC-592 (1); P11): F-02 is gone; the same frozen-sheet
        # contract runs on a surviving single-question shape.
        draft = build_sheet("F-01", refs={"unit": "invoice"}, why_user=why_user(1))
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
        answers = {"1": draft["questions"][0]["options"][0]["label"]}
        (self.root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        final = self.call("record", "answered", "--id", qid, "--raw-reply-file", "reply.txt",
                          "--answers", "answers.json")["item"]
        self.assertEqual((final["state"], final["raw_reply"], final["answers"]), ("answered", reply, answers))
        self.assertEqual(self.call("list", "--json", "--state", "answered")["items"][0]["id"], qid)

    def test_record_review_cli_is_cancelled_with_the_named_error(self):
        # FIX-708 R3 (DEC-640/P11): the old no-bases CLI call reports the named
        # cancellation error instead of recording a review.  FIX-702 adds the
        # evidence-bearing --bases/--bases-json path covered by its own tests.
        draft = build_sheet("F-01", refs={}, why_user=why_user(1))
        qid = self.call("new", input_bytes=json.dumps(draft).encode())["item"]["id"]
        failed = self.call(
            "record", "review", "--id", qid, "--review", "review.md",
            "--conclusion", "1=通过", expect=2,
        )
        self.assertEqual(failed["details"]["cause_key"], "question_review_cancelled")
        self.assertIn("逐问复核已取消（DEC-640）；请直接 ask", failed["error"])

    def test_record_conflicting_subcommand_is_gone(self):
        # FIX-690 K4R / K-07(6) (DEC-592 (1); P11): the domain refuses
        # conflicting records, so the orphan CLI subcommand is removed too.
        # K4R review N-8: pin the C locale so argparse's gettext message is
        # stable across hosts.
        import os
        import subprocess

        env = {**os.environ, "LANGUAGE": "C", "LC_ALL": "C"}
        help_process = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
             "--project-root", str(self.root), "question-batch", "record", "--help"],
            capture_output=True, env=env,
        )
        self.assertEqual(help_process.returncode, 0, help_process.stderr)
        self.assertNotIn("conflicting", help_process.stdout.decode("utf-8"))
        process = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
             "--project-root", str(self.root), "question-batch", "record", "conflicting",
             "--id", "Q-0001"],
            capture_output=True, env=env,
        )
        self.assertEqual(process.returncode, 2, (process.stdout, process.stderr))
        self.assertIn("invalid choice", process.stderr.decode("utf-8"))
