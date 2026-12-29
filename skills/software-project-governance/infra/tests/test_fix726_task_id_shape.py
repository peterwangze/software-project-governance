"""FIX-726 — one strict task-id shape for loop_workflow and review_record.

``is_task_id`` used ``match`` with a ``$`` anchor, which Python also matches
before a trailing newline; the predicate replaced from loop_workflow used a
strict ``\\Z`` fullmatch.  Boundary inputs must get the same conclusion in
both entry points.
"""

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import governance_store as gs  # noqa: E402
import loop_workflow  # noqa: E402
import review_record  # noqa: E402


BOUNDARY_CASES = (
    ("FIX-726", True),
    ("FEAT-137", True),
    ("FIX-726\n", False),
    ("FIX-726\r\n", False),
    ("\nFIX-726", False),
    (" FIX-726", False),
    ("FIX-726 ", False),
    ("\tFIX-726", False),
    ("fix-726", False),
    ("Fix-726", False),
    ("FIX_726", False),
    ("FIX-726.c3m", False),
    ("FIX-726-1", False),
    ("", False),
    (None, False),
)


class TaskIdShapeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()

    def _snapshot(self):
        return {path.relative_to(self.root).as_posix():
                path.read_bytes() if path.is_file() else None
                for path in self.root.rglob("*")}

    def _review(self, task_id):
        return review_record.write_review_record(
            task_id=task_id, round_n=0, result="APPROVED",
            report_path=str(self.root / "report.md"),
            reviewer="Code Reviewer", root=self.root)

    def test_is_task_id_and_pattern_reject_trailing_newline_and_boundaries(self):
        for value, expected in BOUNDARY_CASES:
            with self.subTest(value=value):
                self.assertIs(gs.is_task_id(value), expected)
        # Both in-module writers use ``_TASK_ID_RE.match``; the pattern itself
        # must stay strict so they cannot accept a trailing newline either.
        self.assertIsNone(gs._TASK_ID_RE.match("FIX-726\n"))
        self.assertIsNone(gs._TASK_ID_RE.fullmatch("FIX-726\n"))
        with self.assertRaises(gs.StoreError) as caught:
            gs._locks_common("FIX-726\n")
        self.assertEqual(caught.exception.payload["code"], "schema_violation")

    def test_two_entries_share_one_predicate_and_agree(self):
        self.assertIs(loop_workflow.is_task_id, gs.is_task_id)
        self.assertIs(review_record.is_task_id, gs.is_task_id)
        for value, expected in BOUNDARY_CASES:
            with self.subTest(value=value):
                self.assertIs(loop_workflow.is_task_id(value), expected)
                self.assertIs(review_record.is_task_id(value), expected)

    def test_trailing_newline_and_spaces_rejected_by_both_entries(self):
        for value in ("FIX-726\n", "FIX-726\r", " FIX-726", "FIX-726 ",
                      "\tFIX-726"):
            with self.subTest(value=value):
                before = self._snapshot()
                with self.assertRaises(ValueError) as caught:
                    loop_workflow.start(
                        self.root, unit_id="T-726", task=value, tier="inner",
                        gate="G6", goal="goal", acceptance="acceptance")
                self.assertIn("invalid unit id or loop tier",
                              str(caught.exception))
                summary = self._review(value)
                self.assertEqual(summary.get("code"), "command_refused",
                                 summary)
                self.assertIn("PREFIX-NNN task", summary.get("error", ""))
                self.assertEqual(self._snapshot(), before)

    def test_lowercase_is_unit_identity_not_a_task_id_in_both_entries(self):
        value = "fix-726"
        self.assertFalse(gs.is_task_id(value))
        self.assertFalse(loop_workflow.is_task_id(value))
        self.assertFalse(review_record.is_task_id(value))
        # Without a registered unit review_record refuses it outright.
        missing = self._review(value)
        self.assertEqual(missing.get("code"), "command_refused", missing)
        self.assertIn("PREFIX-NNN task", missing.get("error", ""))
        # loop_workflow accepts it only as a unit identity; review_record then
        # accepts the same string as the registered-unit compatibility input,
        # never as a canonical PREFIX-NNN task id.
        unit = loop_workflow.start(
            self.root, unit_id=value, task=value, tier="inner", gate="G6",
            goal="Alias unit", acceptance="The specified behavior is observed")
        self.assertEqual(unit["flow_unit_id"], value)
        self.assertEqual(unit["task_id"], value)
        (self.root / "report.md").write_text(
            "Candidate observation.\n**审查结论**: **APPROVED**\n",
            encoding="utf-8")
        summary = self._review(value)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["task_id"], value)
        self.assertEqual(summary["review_id"], "REVIEW-fix-726-R0")


if __name__ == "__main__":
    unittest.main()
