"""REL-108 S3 (FIX-557) — ``--round`` accepts ``R3`` on both commands.

Contract (design-0.102.1 §S3 + design-addendum-fix557 §2/§4):

  - one argparse type function normalizes ``3``/``R3``/``r3`` (and
    ``R03``/surrounding blanks) to an int; everything else is passed
    through unchanged and refused by the command on its own JSON face;
  - ``review-record --round R3`` registers round 3;
    ``isolation-snapshot --round R3`` stamps ``SNAP-<task>-R3-…``;
  - ``R``/``r``/``3a``/``RR3``/``""`` are refused with
    ``review_round_not_integer``, the shared verbatim remedy, exit 2,
    stdout JSON and no argparse usage;
  - ``-1`` keeps each command's existing out-of-range refusal.

Real subprocesses against temp governance directories (no mock argparse).
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

CLI = _INFRA_DIR / "verify_workflow.py"

ROUND_REMEDY = (
    "Pass the round as a number: 3, R3 and r3 all mean R3. To refer to an "
    "existing review, pass its id (REVIEW-<task>-R<n>) to the option that "
    "accepts review ids, for example loop gate --review, not to --round."
)

INVALID_ROUND_VALUES = ("R", "r", "3a", "RR3", "")


def _run_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["COLUMNS"] = "200"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    env.pop("GOVERNANCE_CLI_TRACEBACK", None)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120,
    )


class RoundTypeFunctionTests(unittest.TestCase):
    def test_normalizes_number_prefix_and_surrounding_blanks(self):
        from workflow_cli_operations import review_round_arg
        for raw in ("3", "R3", "r3", "R03", " 3 "):
            with self.subTest(raw=raw):
                self.assertEqual(review_round_arg(raw), 3)

    def test_passes_everything_else_through_unchanged(self):
        from workflow_cli_operations import review_round_arg
        for raw in ("R", "r", "3a", "RR3", "", "-1", "+3"):
            with self.subTest(raw=raw):
                self.assertEqual(review_round_arg(raw), raw)


class _CliFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".governance").mkdir()
        self.report = self.root / "review-report.md"
        self.report.write_text(
            "# report\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "a.md").write_text("alpha\n", encoding="utf-8")

    def tearDown(self):
        # Snapshot copies are read-only by design; restore writability so
        # the temp cleanup succeeds on Windows.
        snap_root = self.root / ".governance" / "review-snapshots"
        if snap_root.is_dir():
            for path in snap_root.rglob("*"):
                try:
                    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
        self._tmp.cleanup()

    def review_record(self, round_value, task="FIX-557"):
        return _run_cli([
            "review-record", "--project-root", str(self.root),
            "--task", task, "--round", round_value,
            "--result", "APPROVED", "--report", str(self.report),
            "--reviewer", "Code Reviewer Noether",
        ], self.root)

    def isolation_snapshot(self, round_value, task="FIX-557",
                           domain="docs/a.md"):
        return _run_cli([
            "isolation-snapshot", "--project-root", str(self.root),
            "--action", "create", "--task", task,
            "--files", domain, "--round", round_value,
        ], self.root)


def _json_stdout(testcase, completed):
    """The refusal face: stdout JSON, exit 2, no argparse usage."""
    testcase.assertEqual(completed.returncode, 2, completed.stderr)
    testcase.assertNotIn("usage:", completed.stderr)
    try:
        return json.loads(completed.stdout)
    except ValueError:
        testcase.fail("stdout is not JSON: {0!r}; stderr={1!r}".format(
            completed.stdout, completed.stderr))


class ReviewRecordRoundTests(_CliFixture):
    def test_r3_registers_the_third_round(self):
        completed = self.review_record("R3")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["review_id"], "REVIEW-FIX-557-R3", payload)
        self.assertTrue(
            (self.root / ".governance" / "review-FIX-557-R3.md").is_file())

    def test_invalid_values_are_refused_on_the_json_face(self):
        for raw in INVALID_ROUND_VALUES:
            with self.subTest(raw=raw):
                completed = self.review_record(raw)
                payload = _json_stdout(self, completed)
                message = ("--round must be a round number such as 3, R3 "
                           "or r3 (got {0!r})".format(raw))
                self.assertEqual(payload.get("code"),
                                 "review_round_not_integer", payload)
                self.assertEqual(payload.get("remedy"), ROUND_REMEDY, payload)
                self.assertEqual(payload.get("error"), message, payload)

    def test_minus_one_keeps_the_out_of_range_refusal(self):
        completed = self.review_record("-1")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "command_refused", payload)
        self.assertEqual(payload.get("error"), "round_n must be >= 0", payload)


class IsolationSnapshotRoundTests(_CliFixture):
    def test_r3_stamps_the_third_round_into_the_snapshot_id(self):
        completed = self.isolation_snapshot("R3")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(
            str(payload.get("snapshot_id", "")).startswith(
                "SNAP-FIX-557-R3-"), payload)

    def test_invalid_values_are_refused_on_the_json_face(self):
        for raw in INVALID_ROUND_VALUES:
            with self.subTest(raw=raw):
                completed = self.isolation_snapshot(raw)
                payload = _json_stdout(self, completed)
                message = ("--round must be a round number such as 3, R3 "
                           "or r3 (got {0!r})".format(raw))
                self.assertEqual(payload.get("code"),
                                 "review_round_not_integer", payload)
                self.assertEqual(payload.get("remedy"), ROUND_REMEDY, payload)
                self.assertEqual(payload.get("detail"), message, payload)

    def test_minus_one_keeps_the_out_of_range_refusal(self):
        completed = self.isolation_snapshot("-1")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "schema_violation", payload)
        self.assertEqual(payload.get("detail"),
                         "review_round must be >= 0 (got -1)", payload)


class UnchangedSpellingCommandTests(_CliFixture):
    """The spellings int() already accepted keep registering round 3."""

    def test_unchanged_spellings_register_the_third_round(self):
        for index, raw in enumerate(("03", "+3", " 3 ", "3 ")):
            task = "FIX-{0}".format(650 + index)
            domain = "docs/spelling-{0}.md".format(index)
            (self.root / domain).write_text("alpha\n", encoding="utf-8")
            with self.subTest(command="review-record", raw=raw):
                completed = self.review_record(raw, task=task)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertEqual(payload["review_id"],
                                 "REVIEW-{0}-R3".format(task), payload)
                self.assertTrue(
                    (self.root / ".governance" /
                     "review-{0}-R3.md".format(task)).is_file())
            with self.subTest(command="isolation-snapshot", raw=raw):
                completed = self.isolation_snapshot(
                    raw, task=task, domain=domain)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertTrue(
                    str(payload.get("snapshot_id", "")).startswith(
                        "SNAP-{0}-R3-".format(task)), payload)


class CrossCommandConsistencyTests(_CliFixture):
    def test_same_invalid_value_gives_the_same_code_and_remedy(self):
        record = _json_stdout(self, self.review_record("3a"))
        snapshot = _json_stdout(self, self.isolation_snapshot("3a"))
        self.assertEqual(record.get("code"), snapshot.get("code"))
        self.assertEqual(record.get("code"), "review_round_not_integer")
        self.assertEqual(record.get("remedy"), snapshot.get("remedy"))
        self.assertEqual(record.get("remedy"), ROUND_REMEDY)


class HelpTextTests(unittest.TestCase):
    def test_review_record_help_names_the_r3_spelling(self):
        completed = _run_cli(["review-record", "--help"], _INFRA_DIR)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            "Review round number (e.g. 3 = R3; default 0 = R0)",
            " ".join(completed.stdout.split()))

    def test_isolation_snapshot_help_names_the_r3_spelling(self):
        completed = _run_cli(["isolation-snapshot", "--help"], _INFRA_DIR)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            "Review round stamped into the snapshot id "
            "(e.g. 3 = R3; default 0 = R0)",
            " ".join(completed.stdout.split()))


if __name__ == "__main__":
    unittest.main()
