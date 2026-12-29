"""FIX-706 / FIX-719 — evidence-row gate cell matches the ledger transaction.

A machine-written ``REVIEW-*`` row shows the gate its ledger transaction
natively binds (``loop_binding.gate``); a transaction without a native gate
binding (every ``--record-only`` registration, with or without ``--unit`` /
``--bind-file`` / ``--awaiting-user``) MUST render ``—`` in the gate cell so
Check 30 and Check 30c (``review_identity``) can verify the row against the
authoritative ledger event.  Pre-native historical rows (and the legacy
writer's G11 display label) stay accepted as before.
"""

import contextlib
import io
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
import review_record  # noqa: E402
from loop_workflow import start  # noqa: E402
from review_identity import AggregateReviews, ReviewIdentities  # noqa: E402
from tests.test_review_record import _prepare_review_repository  # noqa: E402
import verify_workflow as vw  # noqa: E402


TASK = "FIX-719"
GATE_CELL_INDEX = 9


class _GateCellCase(unittest.TestCase):
    """Shared real-writer / real-check fixture (no mocked review writers)."""

    def setUp(self):
        self._reports = 0

    def _new_root(self, *, unit=TASK, gate="G6"):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        _prepare_review_repository(root)
        (root / "a.txt").write_text("fixture a\n", encoding="utf-8")
        if unit:
            start(root, unit_id=unit, tier="inner", gate=gate,
                  goal="Prove the review evidence gate cell",
                  acceptance="The evidence row matches its ledger transaction")
        return root, root / ".governance"

    def _write(self, root, *, round_n=0, result="BLOCKED", record_only=True,
               unit_id=None, task=TASK, reviewer="Code Reviewer", **options):
        self._reports += 1
        report = root / f"gate-cell-report-{self._reports}.md"
        if result == "APPROVED_WITH_NOTES":
            report.write_text("**APPROVED_WITH_NOTES**\n\nunresolved_blockers=0\n",
                              encoding="utf-8")
        elif result in ("ABORTED", "UNKNOWN"):
            report.write_text("supervisor terminal observation\n", encoding="utf-8")
        else:
            report.write_text(f"**{result}**\n", encoding="utf-8")
        kwargs = dict(
            root=root, task_id=task, round_n=round_n, result=result,
            report_path=str(report), reviewer=reviewer, record_only=record_only,
        )
        if unit_id is not None:
            kwargs["unit_id"] = unit_id
        kwargs.update(options)
        with contextlib.redirect_stderr(io.StringIO()):
            return review_record.write_review_record(**kwargs)

    def _review_payload(self, gov, review_id):
        events = ledger.LedgerWriter(gov).events
        for event in events:
            if (event.get("kind") == "review_recorded"
                    and (event.get("payload") or {}).get("review_id") == review_id):
                return event["payload"]
        self.fail(f"no review_recorded event for {review_id}")

    def _row(self, gov, review_id):
        for line in (gov / "evidence-log.md").read_text(encoding="utf-8").splitlines():
            if line.startswith(f"| {review_id} |"):
                return line, [cell.strip() for cell in line.split("|")]
        self.fail(f"no evidence row for {review_id}")

    def _set_row_gate(self, gov, review_id, gate):
        path = gov / "evidence-log.md"
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.startswith(f"| {review_id} |"):
                cells = line.split("|")
                cells[GATE_CELL_INDEX] = f" {gate} "
                lines[index] = "|".join(cells)
                path.write_text("".join(lines), encoding="utf-8")
                return
        self.fail(f"no evidence row for {review_id}")

    def _run_checks(self, gov):
        with mock.patch.object(vw, "GOVERNANCE_DIR", gov), \
             mock.patch.object(vw, "SAMPLE_PATH", gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", gov / "evidence-log.md"):
            return vw.check_review_closure(), vw.check_review_machine_provenance()

    def _assert_no_identity_findings(self, gov):
        self.assertEqual([], AggregateReviews(gov).issues)
        closure, provenance = self._run_checks(gov)
        self.assertEqual([], closure["violations"], closure)
        self.assertEqual(
            [], [f for f in closure["warnings"] if f.get("rule") == "REVIEW_IDENTITY"],
            closure)
        self.assertEqual("PASS", provenance["verdict"], provenance)
        self.assertEqual([], provenance["violations"], provenance)
        self.assertEqual([], provenance["warnings"], provenance)
        return closure, provenance

    def _assert_clean_checks(self, gov):
        closure, provenance = self._assert_no_identity_findings(gov)
        self.assertEqual("PASS", closure["verdict"], closure)
        self.assertEqual([], closure["warnings"], closure)


class RecordOnlyGateCellTests(_GateCellCase):
    """FIX-706 / FIX-719: record-only registrations carry no native gate."""

    def _assert_record_only_row_matches_transaction(self, root, gov, result):
        payload = self._review_payload(gov, result["review_id"])
        self.assertNotIn("loop_binding", payload)
        row, cells = self._row(gov, result["review_id"])
        self.assertEqual("—", cells[GATE_CELL_INDEX], row)
        expected = review_record.evidence_gate_cell(
            review_record.review_native_gate(payload))
        self.assertEqual("—", expected)
        self.assertEqual(expected, cells[GATE_CELL_INDEX], row)
        self.assertIn(row, (gov / "evidence-log.md").read_text(encoding="utf-8"))
        self._assert_clean_checks(gov)

    def test_blocked_with_unit_matrix_with_and_without_awaiting_user_and_bind_file(self):
        cases = (
            ("unit-only", {"unit_id": TASK}, False),
            ("unit-only-awaiting_user", {"unit_id": TASK, "awaiting_user": True}, True),
            ("unit-and-bind-file", {"unit_id": TASK, "bind_files": ["a.txt"]}, False),
            ("unit-and-bind-file-awaiting_user",
             {"unit_id": TASK, "bind_files": ["a.txt"], "awaiting_user": True}, True),
        )
        for label, options, awaiting in cases:
            with self.subTest(case=label):
                root, gov = self._new_root()
                if "unit_id" in options:
                    options = dict(options, require_loop=True)
                result = self._write(root, result="BLOCKED", **options)
                self.assertNotIn("error", result, result)
                self.assertIs(result.get("awaiting_user") is True, awaiting, result)
                payload = self._review_payload(gov, result["review_id"])
                self.assertIs(payload.get("awaiting_user") is True, awaiting, payload)
                self._assert_record_only_row_matches_transaction(root, gov, result)

    def test_blocked_single_line_bind_file_matrix_with_and_without_awaiting_user(self):
        for awaiting in (False, True):
            with self.subTest(awaiting_user=awaiting):
                root, gov = self._new_root()
                gated = self._write(
                    root, round_n=0, result="APPROVED", record_only=False,
                    unit_id=TASK, gate_id="G6", require_loop=True,
                    bind_files=["a.txt"])
                self.assertNotIn("error", gated, gated)
                gated_row, gated_cells = self._row(gov, gated["review_id"])
                self.assertEqual("G6", gated_cells[GATE_CELL_INDEX], gated_row)

                options = {"bind_files": ["a.txt"]}
                if awaiting:
                    options["awaiting_user"] = True
                result = self._write(
                    root, round_n=1, result="BLOCKED", **options)
                self.assertNotIn("error", result, result)
                self.assertEqual("implicit", result["line"]["source"])
                self.assertEqual("G6", result["line"]["gate"])
                self._assert_record_only_row_matches_transaction(root, gov, result)

                # The earlier gate-bound row keeps its native gate label.
                _, cells = self._row(gov, gated["review_id"])
                self.assertEqual("G6", cells[GATE_CELL_INDEX])

    def test_approved_record_only_matrix_with_and_without_unit_and_bind_file(self):
        cases = (
            ("unit-only", {"unit_id": TASK}, True),
            ("unit-and-bind-file", {"unit_id": TASK, "bind_files": ["a.txt"]}, True),
            ("bind-file-only", {"bind_files": ["a.txt"]}, False),
            ("unbound", {}, False),
        )
        for label, options, needs_loop in cases:
            with self.subTest(case=label):
                root, gov = self._new_root(unit=TASK if needs_loop else None)
                if needs_loop:
                    options = dict(options, require_loop=True)
                result = self._write(root, result="APPROVED", **options)
                self.assertNotIn("error", result, result)
                self._assert_record_only_row_matches_transaction(root, gov, result)

    def test_checker_rejects_a_gate_label_without_native_binding(self):
        root, gov = self._new_root()
        result = self._write(root, result="BLOCKED", unit_id=TASK, require_loop=True)
        self.assertNotIn("error", result, result)
        self._assert_clean_checks(gov)

        self._set_row_gate(gov, result["review_id"], "G6")
        issues = AggregateReviews(gov).issues
        self.assertTrue(issues, "the checker must expect — when no gate is bound")
        self.assertIn("evidence row", issues[0]["reason"])
        closure, provenance = self._run_checks(gov)
        for report in (closure, provenance):
            findings = report["violations"] + report["warnings"]
            self.assertTrue(
                any(f.get("rule") == "REVIEW_IDENTITY"
                    and f.get("task_id") == TASK
                    and result["review_id"] in f.get("reason", "")
                    for f in findings), report)


class NativeBindingAndPreNativeTests(_GateCellCase):
    """The shared writer/checker rule across the three gate-cell families."""

    def test_shared_rule_definition(self):
        self.assertEqual("G6", review_record.evidence_gate_cell("G6"))
        self.assertEqual("—", review_record.evidence_gate_cell(None))
        self.assertEqual("—", review_record.evidence_gate_cell(""))
        self.assertEqual("G6", review_record.review_native_gate(
            {"loop_binding": {"gate": "G6", "unit": TASK}}))
        self.assertIsNone(review_record.review_native_gate({}))
        self.assertIsNone(review_record.review_native_gate({"loop_binding": {}}))
        self.assertIsNone(review_record.review_native_gate(None))

    def test_native_gate_binding_writes_and_verifies_the_bound_gate(self):
        root, gov = self._new_root()
        result = self._write(
            root, round_n=0, result="APPROVED", record_only=False,
            unit_id=TASK, gate_id="G6", require_loop=True,
            bind_files=["a.txt"])
        self.assertNotIn("error", result, result)
        payload = self._review_payload(gov, result["review_id"])
        gate = review_record.review_native_gate(payload)
        self.assertEqual("G6", gate)
        row, cells = self._row(gov, result["review_id"])
        self.assertEqual(review_record.evidence_gate_cell(gate), cells[GATE_CELL_INDEX], row)
        self.assertEqual("G6", cells[GATE_CELL_INDEX])
        record_file = gov / f"review-{TASK}-R0.md"
        self.assertIn("- gate: G6", record_file.read_text(encoding="utf-8"))
        self._assert_clean_checks(gov)

    def test_no_native_gate_binding_writes_dash_for_record_only(self):
        root, gov = self._new_root()
        result = self._write(root, result="NEEDS_CHANGE", unit_id=TASK,
                             require_loop=True, bind_files=["a.txt"])
        self.assertNotIn("error", result, result)
        payload = self._review_payload(gov, result["review_id"])
        self.assertIsNone(review_record.review_native_gate(payload))
        row, cells = self._row(gov, result["review_id"])
        self.assertEqual("—", cells[GATE_CELL_INDEX], row)
        self._assert_no_identity_findings(gov)

    def test_pre_native_file_binding_historical_g11_row_is_preserved(self):
        class HistoricalDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 11, 19)

        root, gov = self._new_root(unit=None)
        with mock.patch.object(
                ledger, "_now_iso", return_value="2026-11-19T06:13:45+00:00"), \
             mock.patch.object(review_record, "date", HistoricalDate):
            result = self._write(root, round_n=0, result="APPROVED",
                                 record_only=True, bind_files=["a.txt"])
        self.assertNotIn("error", result, result)
        ref = result["review_id"]
        payload = self._review_payload(gov, ref)
        self.assertNotIn("loop_binding", payload)
        self.assertIsNone(review_record.review_native_gate(payload))

        # A current no-binding writer emits the placeholder the checker expects.
        row, cells = self._row(gov, ref)
        self.assertEqual("—", cells[GATE_CELL_INDEX], row)
        self.assertEqual([], AggregateReviews(gov).issues)
        record_file = gov / f"review-{TASK}-R0.md"
        record_bytes = record_file.read_bytes()

        events = ledger.LedgerWriter(gov).events

        # The historical pre-native writer printed G11; the checker preserves it.
        self._set_row_gate(gov, ref, "G11")
        resolved = ReviewIdentities(root, events).resolve(ref, task=TASK)
        self.assertEqual("APPROVED", resolved.file.verdict)
        self.assertEqual([], AggregateReviews(gov).issues)

        # A different gate label is not provable from this payload.
        self._set_row_gate(gov, ref, "G6")
        with self.assertRaisesRegex(ValueError, "evidence row"):
            ReviewIdentities(root, events).resolve(ref, task=TASK)
        self._set_row_gate(gov, ref, "G11")
        self.assertEqual(
            "APPROVED",
            ReviewIdentities(root, events).resolve(ref, task=TASK).file.verdict)
        self.assertEqual(record_bytes, record_file.read_bytes())
        self._assert_no_identity_findings(gov)


if __name__ == "__main__":
    unittest.main()
