"""FIX-686 — per-reviewer-line recheck obligations for record-only reviews.

Covers T1-T11 from .governance/materials/FIX-686/design-v3.md plus the
round-2 review notes (C8/T1 round wording, death-record line_kind scoping).
"""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import authority_ledger as ledger  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import loop_workflow  # noqa: E402
import review_record  # noqa: E402
import verify_workflow as vw  # noqa: E402
from checks import review_domain  # noqa: E402
from tests.test_review_record import _prepare_review_repository  # noqa: E402


TASK = "FIX-686"
LINE_A = "RECHECK-FIX-686-R1-REQUIREMENT-REVIEWER"
LINE_B = "RECHECK-FIX-686-R1-DESIGN-REVIEWER"
LINE_A_SLUG = "REQUIREMENT-REVIEWER"
LINE_B_SLUG = "DESIGN-REVIEWER"


class _Fix686Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        _prepare_review_repository(self.root)
        self.gov = self.root / ".governance"
        self.task = TASK
        (self.root / "a.txt").write_text("fixture a\n", encoding="utf-8")
        (self.root / "b.txt").write_text("fixture b\n", encoding="utf-8")
        self.git("add", "a.txt", "b.txt")
        self._reports = 0

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.root), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.invalid", *args],
            env=clean_git_env(), text=True).strip()

    def write_review(self, round_n, result, reviewer=None, *,
                     report_text=None, **overrides):
        self._reports += 1
        if report_text is None:
            if result == "APPROVED_WITH_NOTES":
                report_text = "**APPROVED_WITH_NOTES**\n\nunresolved_blockers=0\n"
            elif result in ("ABORTED", "UNKNOWN"):
                report_text = "supervisor terminal record\n"
            else:
                report_text = f"**{result}**\n"
        report = self.root / f"fix686-report-{self._reports}.md"
        report.write_text(report_text, encoding="utf-8")
        kwargs = dict(
            root=self.root, task_id=self.task, round_n=round_n, result=result,
            report_path=str(report), reviewer=reviewer)
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)

    def events(self):
        return ledger.LedgerWriter(self.gov).events

    def open_keys(self):
        state = ledger.LedgerWriter(self.gov).state
        return {ledger.obligation_key(item)
                for item in state["open_recheck_obligations"]}

    def states(self, summary):
        return {(row["id"], row["state"]) for row in summary.get("obligations", [])}

    def report_accepting(self, name, result, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path


class Fix686ObligationLineTests(_Fix686Base):
    def test_t1_doc030_shape_two_record_only_lines_keep_their_own_round_obligations(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Requirement Reviewer",
                               record_only=True)
        self.assertNotIn("error", a0, a0)
        self.assertEqual(a0["obligations"], [
            {"id": LINE_A, "state": "registered", "by": a0["review_id"]}])

        b0 = self.write_review(0, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True)
        self.assertNotIn("error", b0, b0)
        self.assertEqual(b0["obligations"], [
            {"id": LINE_B, "state": "registered", "by": b0["review_id"]}])

        self.assertEqual(self.open_keys(), {LINE_A, LINE_B})

        b1 = self.write_review(1, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True)
        self.assertNotIn("error", b1, b1)
        self.assertEqual(self.states(b1), {
            (LINE_B, "cleared"),
            ("RECHECK-FIX-686-R2-DESIGN-REVIEWER", "registered"),
        })
        self.assertEqual(self.open_keys(), {
            LINE_A, "RECHECK-FIX-686-R2-DESIGN-REVIEWER"})

        events = self.events()
        registered_b0 = next(
            event["payload"] for event in events
            if event["kind"] == "recheck_obligation_registered"
            and event["payload"].get("obligation_id") == LINE_B)
        self.assertEqual(registered_b0["line_kind"], "record_only")
        self.assertEqual(registered_b0["line_reviewer"], "Design Reviewer")
        self.assertEqual(registered_b0["line_reviewer_slug"], LINE_B_SLUG)
        recorded_b0 = next(
            event["payload"] for event in events
            if event["kind"] == "review_recorded"
            and event["payload"].get("reviewer") == "Design Reviewer"
            and event["payload"].get("round") == 0)
        self.assertEqual(recorded_b0["line_kind"], "record_only")
        self.assertEqual(recorded_b0["line_reviewer"], "Design Reviewer")
        self.assertEqual(recorded_b0["line_reviewer_slug"], LINE_B_SLUG)

    def test_t2_cross_line_does_not_clear_and_same_line_with_changed_binding_clears(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Requirement Reviewer",
                               record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", a0, a0)
        b0 = self.write_review(0, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", b0, b0)
        b1 = self.write_review(1, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", b1, b1)

        b2 = self.write_review(2, "APPROVED", "Design Reviewer",
                               record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", b2, b2)
        self.assertEqual(self.states(b2), {
            ("RECHECK-FIX-686-R2-DESIGN-REVIEWER", "cleared")})
        self.assertEqual(self.open_keys(), {LINE_A})

        a1 = self.write_review(1, "APPROVED", "Requirement Reviewer",
                               record_only=True, bind_files=["b.txt"])
        self.assertNotIn("error", a1, a1)
        self.assertEqual(self.states(a1), {(LINE_A, "cleared")})
        self.assertEqual(self.open_keys(), set())

    def test_t3_same_reviewer_different_object_and_tree_stays_same_line(self):
        r0 = self.write_review(0, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", r0, r0)
        r1 = self.write_review(1, "APPROVED", "Design Reviewer",
                               record_only=True, bind_files=["b.txt"])
        self.assertNotIn("error", r1, r1)
        self.assertEqual(self.states(r1), {(LINE_B, "cleared")})
        self.assertEqual(self.open_keys(), set())

        tree1 = self.git("rev-parse", "HEAD^{tree}")
        subject = self.root / "subject.txt"
        subject.write_text("fixture tree two\n", encoding="utf-8")
        self.git("add", "subject.txt")
        tree2 = self.git("write-tree")
        t0 = self.write_review(
            0, "NEEDS_CHANGE", "Requirement Reviewer", record_only=True,
            task_id="FIX-687", bind_tree=tree1,
            report_text=f"Tree {tree1} reviewed.\n**NEEDS_CHANGE**\n")
        self.assertNotIn("error", t0, t0)
        self.assertEqual(self.states(t0), {
            ("RECHECK-FIX-687-R1-REQUIREMENT-REVIEWER", "registered")})
        t1 = self.write_review(
            1, "APPROVED", "Requirement Reviewer", record_only=True,
            task_id="FIX-687", bind_tree=tree2,
            report_text=f"Tree {tree2} reviewed.\n**APPROVED**\n")
        self.assertNotIn("error", t1, t1)
        self.assertEqual(self.states(t1), {
            ("RECHECK-FIX-687-R1-REQUIREMENT-REVIEWER", "cleared")})
        self.assertEqual(self.open_keys(), set())

    def test_t4_same_scope_different_reviewers_are_separate_lines(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        report0 = self.report_accepting(
            "t4-r0.md", "NEEDS_CHANGE", f"Tree {tree}.\n**NEEDS_CHANGE**\n")
        report1 = self.report_accepting(
            "t4-r1.md", "APPROVED", f"Tree {tree}.\n**APPROVED**\n")
        report2 = self.report_accepting(
            "t4-r2.md", "APPROVED", f"Tree {tree}.\n**APPROVED**\n")
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                               record_only=True, bind_files=["a.txt"],
                               bind_tree=tree, report_path=str(report0))
        self.assertNotIn("error", a0, a0)
        key = "RECHECK-FIX-686-R1-REVIEWER-A"
        self.assertEqual(a0["obligations"], [
            {"id": key, "state": "registered", "by": a0["review_id"]}])

        b1 = self.write_review(1, "APPROVED", "Reviewer B",
                               record_only=True, bind_files=["a.txt"],
                               bind_tree=tree, report_path=str(report1))
        self.assertNotIn("error", b1, b1)
        self.assertEqual(b1["obligations"], [])
        self.assertEqual(self.open_keys(), {key})

        a1 = self.write_review(1, "APPROVED", "Reviewer A",
                               record_only=True, bind_files=["a.txt"],
                               bind_tree=tree, report_path=str(report2))
        self.assertNotIn("error", a1, a1)
        self.assertEqual(self.states(a1), {(key, "cleared")})
        self.assertEqual(self.open_keys(), set())

    def test_t5_death_handoff_clears_only_the_dead_reviewers_obligation(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        self.assertEqual(self.open_keys(), {key_a})

        death = self.write_review(1, "ABORTED", "Reviewer A", record_only=True,
                                  abort_reason="agent died mid-review")
        self.assertNotIn("error", death, death)
        self.assertEqual(death["obligations"], [])
        self.assertEqual(self.open_keys(), {key_a})

        relief = self.write_review(1, "APPROVED", "Reviewer B", record_only=True)
        self.assertNotIn("error", relief, relief)
        self.assertEqual(relief["obligations"], [
            {"id": key_a, "state": "cleared", "by": relief["review_id"]}])
        self.assertEqual(self.open_keys(), set())
        cleared = [event for event in self.events()
                   if event["kind"] == "recheck_obligation_cleared"]
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["payload"]["obligation_id"], key_a)
        self.assertEqual(cleared[0]["payload"]["cleared_by"], relief["review_id"])

    def test_t5_negative_death_of_another_line_does_not_clear(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        death_b = self.write_review(1, "ABORTED", "Reviewer B", record_only=True,
                                    abort_reason="B died")
        self.assertNotIn("error", death_b, death_b)
        relief_b = self.write_review(1, "APPROVED", "Reviewer B Relief",
                                     record_only=True)
        self.assertNotIn("error", relief_b, relief_b)
        self.assertEqual(relief_b["obligations"], [])
        self.assertEqual(self.open_keys(), {key_a})

    def test_t5_negative_plain_approved_without_death_does_not_clear(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        b1 = self.write_review(1, "APPROVED", "Reviewer B", record_only=True)
        self.assertNotIn("error", b1, b1)
        self.assertEqual(b1["obligations"], [])
        self.assertEqual(self.open_keys(), {key_a})

    def test_t5_multiple_open_obligations_only_dead_line_is_cleared(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        b0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer B", record_only=True)
        self.assertNotIn("error", b0, b0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        key_b = "RECHECK-FIX-686-R1-REVIEWER-B"
        self.assertEqual(self.open_keys(), {key_a, key_b})
        death_a = self.write_review(1, "ABORTED", "Reviewer A", record_only=True,
                                    abort_reason="A died")
        self.assertNotIn("error", death_a, death_a)
        relief_c = self.write_review(1, "APPROVED", "Reviewer C", record_only=True)
        self.assertNotIn("error", relief_c, relief_c)
        self.assertEqual(relief_c["obligations"], [
            {"id": key_a, "state": "cleared", "by": relief_c["review_id"]}])
        self.assertEqual(self.open_keys(), {key_b})

    def test_t5_unknown_death_also_hands_off(self):
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        unknown = self.write_review(1, "UNKNOWN", "Reviewer A", record_only=True,
                                    abort_reason="agent state unknown")
        self.assertNotIn("error", unknown, unknown)
        self.assertEqual(self.open_keys(), {key_a})
        relief = self.write_review(1, "APPROVED", "Reviewer B", record_only=True)
        self.assertNotIn("error", relief, relief)
        self.assertEqual(self.states(relief), {(key_a, "cleared")})
        self.assertEqual(self.open_keys(), set())

    def test_t5_death_without_record_only_marker_does_not_hand_off(self):
        # Note 2: only marked record-only death records enter the handoff set.
        a0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.assertNotIn("error", a0, a0)
        key_a = "RECHECK-FIX-686-R1-REVIEWER-A"
        death = self.write_review(1, "ABORTED", "Reviewer A", record_only=False,
                                  abort_reason="legacy death shape")
        self.assertNotIn("error", death, death)
        relief = self.write_review(1, "APPROVED", "Reviewer B", record_only=True)
        self.assertNotIn("error", relief, relief)
        self.assertEqual(relief["obligations"], [])
        self.assertEqual(self.open_keys(), {key_a})

    def test_t7_unit_scoped_record_only_uses_reviewer_key(self):
        loop_workflow.start(self.root, unit_id=self.task, tier="inner",
                            goal="Review the unit artifact",
                            acceptance="The record-only line is tracked")
        r0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                               record_only=True, unit_id=self.task)
        self.assertNotIn("error", r0, r0)
        key = "RECHECK-FIX-686-R1-REVIEWER-A"
        self.assertEqual(r0["obligations"], [
            {"id": key, "state": "registered", "by": r0["review_id"]}])
        self.assertNotIn("RECHECK-FIX-686-G6-R1", self.open_keys())
        r1 = self.write_review(1, "APPROVED", "Reviewer A",
                               record_only=True, unit_id=self.task)
        self.assertNotIn("error", r1, r1)
        self.assertEqual(self.states(r1), {(key, "cleared")})
        self.assertEqual(self.open_keys(), set())

    def test_t8_legacy_task_key_and_missing_reviewer_are_compatible(self):
        old = self.write_review(0, "NEEDS_CHANGE", None, record_only=False)
        self.assertNotIn("error", old, old)
        old_key = "RECHECK-FIX-686-R1"
        self.assertEqual(old["obligations"], [
            {"id": old_key, "state": "registered", "by": old["review_id"]}])
        events_path = self.gov / "authority-ledger" / "events.jsonl"
        legacy_bytes = events_path.read_bytes()
        old_recorded = next(event["payload"] for event in self.events()
                            if event["kind"] == "review_recorded")
        for field in review_record.LINE_MARKER_FIELDS:
            self.assertNotIn(field, old_recorded)

        r1 = self.write_review(1, "APPROVED", "Reviewer X", record_only=True)
        self.assertNotIn("error", r1, r1)
        self.assertEqual(self.states(r1), {(old_key, "cleared")})
        self.assertEqual(self.open_keys(), set())
        self.assertTrue(events_path.read_bytes().startswith(legacy_bytes))

        missing = self.write_review(0, "NEEDS_CHANGE", None,
                                    task_id="FIX-687", record_only=True)
        self.assertNotIn("error", missing, missing)
        missing_key = "RECHECK-FIX-687-R1"
        self.assertEqual(missing["obligations"], [
            {"id": missing_key, "state": "registered", "by": missing["review_id"]}])
        reg = next(event["payload"] for event in self.events()
                   if event["kind"] == "recheck_obligation_registered"
                   and event["payload"].get("obligation_id") == missing_key)
        self.assertEqual(reg["line_kind"], "record_only")
        self.assertEqual(reg["line_reviewer"], "unknown")
        self.assertIsNone(reg["line_reviewer_slug"])
        recorded = next(event["payload"] for event in self.events()
                        if event["kind"] == "review_recorded"
                        and event["payload"].get("task_id") == "FIX-687")
        self.assertEqual(recorded["line_kind"], "record_only")
        self.assertIsNone(recorded["line_reviewer_slug"])

        clear = self.write_review(1, "APPROVED", "Reviewer X",
                                  task_id="FIX-687", record_only=True)
        self.assertNotIn("error", clear, clear)
        self.assertEqual(self.states(clear), {(missing_key, "cleared")})
        self.assertEqual(self.open_keys(), set())

        unknown = self.write_review(0, "NEEDS_CHANGE", "unknown",
                                    task_id="FIX-688", record_only=True)
        self.assertNotIn("error", unknown, unknown)
        self.assertEqual(unknown["obligations"], [
            {"id": "RECHECK-FIX-688-R1", "state": "registered",
             "by": unknown["review_id"]}])
        unknown_reg = next(event["payload"] for event in self.events()
                           if event["kind"] == "recheck_obligation_registered"
                           and event["payload"].get("obligation_id") == "RECHECK-FIX-688-R1")
        self.assertIsNone(unknown_reg["line_reviewer_slug"])

    def test_t9_gate_bound_payloads_unchanged_and_cleared_on_next_round(self):
        loop_workflow.start(self.root, unit_id=self.task, tier="inner",
                            goal="Review the gated unit",
                            acceptance="The gate review is recorded")
        g0 = self.write_review(
            0, "NEEDS_CHANGE", "Code Reviewer", record_only=False,
            unit_id=self.task, gate_id="G6", require_loop=True,
            bind_files=["subject.txt"])
        self.assertNotIn("error", g0, g0)
        gate_key = "RECHECK-FIX-686-G6-R1"
        self.assertEqual(g0["obligations"], [
            {"id": gate_key, "state": "registered", "by": g0["review_id"]}])
        txn = g0["ledger"]["transaction_id"]
        events = [event for event in self.events()
                  if event["transaction_id"] == txn]
        self.assertEqual([event["kind"] for event in events],
                         ["review_recorded", "recheck_obligation_registered"])
        recorded = events[0]["payload"]
        registered = events[1]["payload"]
        # FIX-720 adds the optional path_window anchor copy to the payload;
        # the previous gate-bound fields stay unchanged.
        self.assertEqual(set(recorded), {
            "review_id", "task_id", "round", "verdict", "reviewer",
            "report_path", "report_sha256", "commit", "worktree",
            "bindings", "scope", "loop_binding", "path_window"})
        self.assertEqual(set(registered), {
            "obligation_id", "task_id", "round", "created_by", "gate_scope",
            "prev_report", "prev_report_sha256", "commit"})
        self.assertEqual(registered["gate_scope"], "FIX-686-G6")
        self.assertEqual(registered["obligation_id"], gate_key)

        g1 = self.write_review(
            1, "APPROVED", "Code Reviewer", record_only=False,
            unit_id=self.task, gate_id="G6", require_loop=True,
            bind_files=["subject.txt"])
        self.assertNotIn("error", g1, g1)
        self.assertEqual(g1["obligations"], [
            {"id": gate_key, "state": "cleared", "by": g1["review_id"]}])
        self.assertEqual(self.open_keys(), set())

    def test_t9_aborted_and_unknown_deaths_do_not_discharge_record_only_obligation(self):
        self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        key = "RECHECK-FIX-686-R1-REVIEWER-A"
        aborted = self.write_review(1, "ABORTED", "Reviewer A", record_only=True,
                                    abort_reason="agent died")
        self.assertNotIn("error", aborted, aborted)
        self.assertEqual(aborted["obligations"], [])
        self.assertEqual(self.open_keys(), {key})

        self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                          task_id="FIX-687", record_only=True)
        key_unknown = "RECHECK-FIX-687-R1-REVIEWER-A"
        unknown = self.write_review(1, "UNKNOWN", "Reviewer A",
                                    task_id="FIX-687", record_only=True,
                                    abort_reason="agent state unknown")
        self.assertNotIn("error", unknown, unknown)
        self.assertEqual(unknown["obligations"], [])
        self.assertEqual(self.open_keys(), {key, key_unknown})

    def test_t9_parking_keeps_record_only_obligation_and_adds_no_line_marker(self):
        loop_workflow.start(self.root, unit_id=self.task, tier="inner",
                            goal="Review the parked unit",
                            acceptance="The parked receipt keeps obligations")
        r0 = self.write_review(0, "NEEDS_CHANGE", "Observer",
                               record_only=True, unit_id=self.task)
        self.assertNotIn("error", r0, r0)
        key = "RECHECK-FIX-686-R1-OBSERVER"
        self.assertEqual(self.states(r0), {(key, "registered")})
        parked = self.write_review(
            1, "BLOCKED", "Coordinator", record_only=True, unit_id=self.task,
            awaiting_user=True)
        self.assertNotIn("error", parked, parked)
        self.assertIs(parked.get("awaiting_user"), True)
        self.assertEqual(parked["obligations"], [
            {"id": key, "state": "kept_open", "by": parked["review_id"]}])
        self.assertEqual(self.open_keys(), {key})
        txn = parked["ledger"]["transaction_id"]
        events = [event for event in self.events()
                  if event["transaction_id"] == txn]
        self.assertEqual([event["kind"] for event in events],
                         ["review_recorded"])
        recorded = events[0]["payload"]
        self.assertIs(recorded.get("awaiting_user"), True)
        for field in review_record.LINE_MARKER_FIELDS:
            self.assertNotIn(field, recorded)

    def test_t9_duplicate_same_line_registration_is_already_open(self):
        first = self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                                  record_only=True)
        self.assertNotIn("error", first, first)
        key = "RECHECK-FIX-686-R1-REVIEWER-A"
        retry = self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                                  record_only=True, force=True)
        self.assertNotIn("error", retry, retry)
        self.assertEqual(retry["obligations"], [
            {"id": key, "state": "already_open", "by": retry["review_id"]}])
        registered = [event for event in self.events()
                      if event["kind"] == "recheck_obligation_registered"
                      and event["payload"].get("obligation_id") == key]
        self.assertEqual(len(registered), 1)
        self.assertEqual(self.open_keys(), {key})

    def test_t9_p1_7_gate_round_does_not_clear_record_only_obligation(self):
        loop_workflow.start(self.root, unit_id=self.task, tier="inner",
                            goal="Review the gated follow-up",
                            acceptance="Both records are independent")
        r0 = self.write_review(0, "NEEDS_CHANGE", "Reviewer A",
                               record_only=True)
        self.assertNotIn("error", r0, r0)
        key = "RECHECK-FIX-686-R1-REVIEWER-A"
        self.assertEqual(self.open_keys(), {key})
        g1 = self.write_review(
            1, "APPROVED", "Code Reviewer", record_only=False,
            unit_id=self.task, gate_id="G6", require_loop=True,
            bind_files=["subject.txt"])
        self.assertNotIn("error", g1, g1)
        self.assertEqual(g1["obligations"], [])
        self.assertEqual(self.open_keys(), {key})
        cleared = [event for event in self.events()
                   if event["kind"] == "recheck_obligation_cleared"]
        self.assertEqual(cleared, [])


class Fix686Check30LineTests(_Fix686Base):
    def _entry(self, round_n, conclusion, day, *, slug=None, reviewer=None,
               task=TASK, entry_id=None, **extra):
        entry = {
            "id": entry_id or f"REVIEW-{task}-R{round_n}",
            "task_ref": task,
            "registered_round": round_n,
            "conclusion": conclusion,
            "date": day,
            "source_format": "machine",
        }
        if slug:
            entry["line_kind"] = "record_only"
            entry["line_reviewer_slug"] = slug
            entry["line_reviewer"] = reviewer or slug
        entry.update(extra)
        return entry

    def test_t6_two_marked_lines_report_v6_per_line(self):
        entries = [
            self._entry(0, "NEEDS_CHANGE", "2026-08-01", slug="REVIEWER-A"),
            self._entry(1, "APPROVED", "2026-08-02", slug="REVIEWER-B",
                        entry_id="REVIEW-FIX-686-R1-REVIEWER-B"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        v6 = [v for v in res["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertIn("line REVIEWER-A R0=NEEDS_CHANGE not revisited",
                      v6[0]["reason"])
        self.assertIn("next_round=REVIEW-FIX-686-R1", v6[0]["reason"])

    def test_t6_single_marked_line_with_gate_round_stays_task_level(self):
        entries = [
            self._entry(0, "NEEDS_CHANGE", "2026-08-01", slug="REVIEWER-A"),
            self._entry(1, "APPROVED", "2026-08-02", gate="G6",
                        unit=TASK, entry_id="REVIEW-FIX-686-R1"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual([v for v in res["violations"] if v["rule"] == "V6"], [])

    def test_t6_unmarked_legacy_entries_stay_task_level(self):
        entries = [
            self._entry(0, "NEEDS_CHANGE", "2026-08-01"),
            self._entry(1, "APPROVED", "2026-08-02",
                        entry_id="REVIEW-FIX-686-R1"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual([v for v in res["violations"] if v["rule"] == "V6"], [])

    def test_t6_over_limit_line_count_does_not_double_report_v6(self):
        entries = [
            self._entry(round_n, "NEEDS_CHANGE", "2026-08-01",
                        slug="REVIEWER-A")
            for round_n in range(4)
        ]
        entries.append(self._entry(
            4, "APPROVED", "2026-08-05", slug="REVIEWER-B",
            entry_id="REVIEW-FIX-686-R4-REVIEWER-B"))
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual([v for v in res["violations"] if v["rule"] == "V6"], [])

    def test_t6_live_path_reads_line_markers_from_ledger_payload(self):
        self.write_review(0, "NEEDS_CHANGE", "Reviewer A", record_only=True)
        self.write_review(1, "APPROVED", "Reviewer B", record_only=True)
        with mock.patch.object(vw, "GOVERNANCE_DIR", self.gov), \
             mock.patch.object(vw, "SAMPLE_PATH", self.gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", self.gov / "evidence-log.md"), \
             mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=-1):
            res = vw.check_review_closure()
        v6 = [v for v in res["violations"]
              if v["rule"] == "V6" and v.get("task_id") == TASK]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertIn("line REVIEWER-A", v6[0]["reason"])

    def test_p2_marked_line_latest_non_nc_keeps_task_level_v6(self):
        entries = [
            self._entry(0, "APPROVED", "2026-08-01", slug="REVIEWER-B",
                        entry_id="REVIEW-FIX-686-R0-REVIEWER-B"),
            self._entry(1, "NEEDS_CHANGE", "2026-08-01",
                        entry_id="REVIEW-FIX-686-R1"),
            self._entry(1, "ABORTED", "2026-08-01", slug="REVIEWER-A",
                        entry_id="REVIEW-FIX-686-R1-REVIEWER-A"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        v6 = [v for v in res["violations"]
              if v["rule"] == "V6" and v.get("task_id") == TASK]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertTrue(v6[0]["reason"].startswith("R1=NEEDS_CHANGE"), v6[0]["reason"])
        self.assertNotIn("line REVIEWER", v6[0]["reason"])

    def test_p3_marked_death_then_supplement_does_not_report_line_v6(self):
        entries = [
            self._entry(0, "NEEDS_CHANGE", "2026-08-01", slug="REVIEWER-A",
                        entry_id="REVIEW-FIX-686-R0-REVIEWER-A"),
            self._entry(1, "ABORTED", "2026-08-01", slug="REVIEWER-A",
                        entry_id="REVIEW-FIX-686-R1-REVIEWER-A"),
            self._entry(1, "APPROVED", "2026-08-02", slug="REVIEWER-B",
                        entry_id="REVIEW-FIX-686-R1-REVIEWER-B"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual(
            [v for v in res["violations"]
             if v["rule"] == "V6" and v.get("task_id") == TASK], [])

    def test_p3_line_segment_over_limit_skips_only_per_line_v6_branch(self):
        from checks import review_fuse
        entries = [
            self._entry(0, "NEEDS_CHANGE", "2026-08-01", slug="REVIEWER-A",
                        entry_id="REVIEW-FIX-686-R0-REVIEWER-A", chain="C-A0"),
            self._entry(1, "NEEDS_CHANGE", "2026-08-01", slug="REVIEWER-A",
                        entry_id="REVIEW-FIX-686-R1-REVIEWER-A", chain="C-A1"),
            self._entry(2, "APPROVED", "2026-08-02", slug="REVIEWER-B",
                        entry_id="REVIEW-FIX-686-R2-REVIEWER-B", chain="C-B2"),
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24), \
             mock.patch.object(review_fuse, "load_segment_fuse_limit",
                               return_value=(1, [])):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual(res["violations"], [])

    def test_t10_ledger_variant_unmarked_records_stay_task_level(self):
        r0 = self.write_review(0, "NEEDS_CHANGE", "Requirement Reviewer",
                               record_only=False, task_id="DOC-030")
        self.assertNotIn("error", r0, r0)
        r1 = self.write_review(1, "APPROVED", "Design Reviewer",
                               record_only=False, task_id="DOC-030")
        self.assertNotIn("error", r1, r1)
        for event in self.events():
            payload = event["payload"]
            self.assertNotIn("line_kind", payload)
        with mock.patch.object(vw, "GOVERNANCE_DIR", self.gov), \
             mock.patch.object(vw, "SAMPLE_PATH", self.gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", self.gov / "evidence-log.md"), \
             mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=-1):
            live = vw.check_review_closure()
        self.assertEqual(
            [v for v in live["violations"]
             if v["rule"] == "V6" and v.get("task_id") == "DOC-030"], [])
        fixture = vw.check_review_closure(
            review_sequence=[
                {"id": "REVIEW-DOC-030-R0", "task_ref": "DOC-030",
                 "conclusion": "NEEDS_CHANGE", "date": "2026-08-01",
                 "source_format": "machine"},
                {"id": "REVIEW-DOC-030-R1", "task_ref": "DOC-030",
                 "conclusion": "APPROVED", "date": "2026-08-02",
                 "source_format": "machine"},
            ], plan_tracker_completed={})
        self.assertEqual(
            [v for v in fixture["violations"]
             if v["rule"] == "V6" and v.get("task_id") == "DOC-030"], [])

    def test_t10_unmarked_doc030_fixture_stays_task_level_with_old_date(self):
        entries = [
            {"id": "REVIEW-DOC-030-R0", "task_ref": "DOC-030",
             "conclusion": "NEEDS_CHANGE", "date": "2026-08-01",
             "source_format": "machine"},
            {"id": "REVIEW-DOC-030-R1", "task_ref": "DOC-030",
             "conclusion": "APPROVED", "date": "2026-08-02",
             "source_format": "machine"},
        ]
        with mock.patch.object(review_domain, "_review_revisit_window_hours",
                               return_value=24):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual(
            [v for v in res["violations"]
             if v["rule"] == "V6" and v.get("task_id") == "DOC-030"], [])


class Fix686RegressionTests(_Fix686Base):
    def test_t11_check21_keys_and_pass_unchanged_on_two_lines(self):
        r0 = self.write_review(0, "NEEDS_CHANGE", "Code Reviewer",
                               record_only=True)
        self.assertNotIn("error", r0, r0)
        d0 = self.write_review(0, "NEEDS_CHANGE", "Design Reviewer",
                               record_only=True)
        self.assertNotIn("error", d0, d0)
        evidence = self.gov / "evidence-log.md"
        with evidence.open("a", encoding="utf-8") as fh:
            fh.write(
                "\n| EVD-9999 | FIX-686 | 实现 | 实现 FIX-686 | 事实依据：测试 | "
                "skills/software-project-governance/infra/review_record.py | "
                "Developer | 2026-12-16 | — | 已完成 |\n")
        (self.gov / "plan-tracker.md").write_text(
            "# Plan\n\n| 优先级 | ID | 描述 | 状态 |\n| --- | --- | --- | --- |\n"
            "| P2 | FIX-686 | fixture | 进行中 |\n", encoding="utf-8")
        with mock.patch.object(vw, "GOVERNANCE_DIR", self.gov), \
             mock.patch.object(vw, "SAMPLE_PATH", self.gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", self.gov / "evidence-log.md"):
            r = vw.check_review_debt()
        self.assertEqual(r["total_tasks"], 1)
        self.assertEqual(r["review_debt_count"], 0)
        self.assertEqual(r["review_debt_tasks"], [])
        self.assertEqual(r["spawn_gap_tasks"], [])
        self.assertEqual(r["degraded_fuse_tasks"], [])
        self.assertEqual(r["task_diagnostics"]["FIX-686"], {
            "evidence_origin": "delivery",
            "supporting_rows": ["EVD-9999"],
        })
        self.assertTrue(r["pass"])
        self.assertFalse(r.get("unresolved_reviews"))

    def test_t11_check30c_machine_record_still_passes(self):
        row = (
            "| REVIEW-FIX-686-R0-REQUIREMENT-REVIEWER | FIX-686 | 治理记录 | "
            "review-record CLI 机器写入 review 结论记录（round 0） | "
            "事实依据：review-record 输出摘要（机器写入） | r.md; "
            "review-FIX-686-R0-requirement-reviewer.md | Requirement Reviewer | "
            "2026-12-16 | G11 | NEEDS_CHANGE |"
        )
        file_text = "\n".join([
            "# Review Record (machine-written by review-record)",
            "",
            "- task: FIX-686",
            "- round: R0",
            "- date: 2026-12-16",
            "- reviewer: Requirement Reviewer",
            "- report: r.md",
            "- wiring: pending",
            "",
            "**审查结论**: **NEEDS_CHANGE**",
            "",
            "## 复审必达（NEEDS_CHANGE）",
            "",
            "- next_round: REVIEW-FIX-686-R1",
            "- prev_report: r.md",
            "",
        ])
        r = vw.check_review_machine_provenance(
            review_rows=[row],
            review_files={
                "review-FIX-686-R0-requirement-reviewer.md": file_text})
        self.assertEqual(r["verdict"], "PASS", r)
        self.assertEqual(r["violations"], [])


if __name__ == "__main__":
    unittest.main()
