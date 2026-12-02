"""The real review writer validates its final evidence row before any durable write."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.test_review_record import _prepare_review_repository

_INFRA = Path(__file__).resolve().parents[1]


class ReviewEvidenceShapeTests(unittest.TestCase):
    def review(self, root, *, reviewer="Ada", report="report.md", result="APPROVED", round_n=0, args=()):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(_INFRA / "verify_workflow.py"),
             "--project-root", str(root), "review-record", "--task", "FIX-901",
             "--round", str(round_n), "--result", result, "--report", report,
             "--reviewer", reviewer, *args],
            cwd=root, capture_output=True,
        )

    def review_host(self, root):
        _prepare_review_repository(root)
        gov = root / ".governance"
        (gov / "evidence-log.md").write_text("# Evidence\n", encoding="utf-8")
        return gov

    def persistent_files(self, governance_dir):
        return {
            path.relative_to(governance_dir): path.read_bytes()
            for path in governance_dir.rglob("*")
            if path.is_file() and path.name != "review-record.lock"
        }

    def assert_reviewer_control_character(self, problem, codepoint, cause_key):
        self.assertEqual("control_character", problem["code"])
        self.assertEqual("validation", problem["disposition"])
        self.assertTrue(problem["remedy"])
        details = problem["details"]
        self.assertEqual(cause_key, details["cause_key"])
        self.assertEqual(1, details["occurrence_count"])
        self.assertEqual(
            [("--reviewer", codepoint)],
            [(hit["where"], hit["codepoint"]) for hit in details["occurrences"]],
        )

    def test_unsupported_row_shapes_are_refused_before_review_transaction(self):
        examples = (
            ('Code Reviewer "Ada', "report.md", "actor", "U+0022", None),
            ("Code|Reviewer", "report.md", "actor", "U+007C", None),
            ("Code\nReviewer", "report.md", "actor", "U+000A", None),
            ("Code\rReviewer", "report.md", "actor", "U+000D", "control"),
            ("Release | QA\nAda", "report.md", "actor", "U+000A", None),
            ("Release | QA\rAda", "report.md", "actor", "U+000D", "control"),
            ("Code Reviewer", "report[phase.md", "artifacts", "U+005B", None),
        )
        for reviewer, report, column, codepoint, reviewer_cause in examples:
            with self.subTest(column=column, codepoint=codepoint), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                gov = self.review_host(root)
                (root / report).write_text("# Review report\n\n**APPROVED**\n", encoding="utf-8")
                before = self.persistent_files(gov)
                result = self.review(root, reviewer=reviewer, report=report)
                self.assertEqual(2, result.returncode, result.stdout)
                problem = json.loads(result.stdout)
                if reviewer_cause is None:
                    self.assertEqual("command_refused", problem["code"])
                    self.assertEqual("validation", problem["disposition"])
                    self.assertTrue(problem["remedy"])
                    diagnostic = json.dumps(problem["details"])
                    self.assertIn(column, diagnostic)
                    self.assertIn(codepoint, diagnostic)
                else:
                    self.assert_reviewer_control_character(problem, codepoint, reviewer_cause)
                self.assertEqual(before, self.persistent_files(gov))

    def test_unicode_line_boundaries_cannot_poison_the_next_review(self):
        for separator, cause_key in (
            ("\u0085", "control"),
            ("\u2028", "line_separator"),
            ("\u2029", "line_separator"),
        ):
            with self.subTest(separator=repr(separator)), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                gov = self.review_host(root)
                first = self.review(root)
                self.assertEqual(0, first.returncode, first.stdout)
                before = self.persistent_files(gov)
                malformed = self.review(root, reviewer="QA" + separator + "Ada", round_n=1)
                self.assertEqual(2, malformed.returncode, malformed.stdout)
                problem = json.loads(malformed.stdout)
                self.assert_reviewer_control_character(
                    problem, f"U+{ord(separator):04X}", cause_key,
                )
                self.assertEqual(before, self.persistent_files(gov))
                after = self.review(root, reviewer="QA\u2003Ada", round_n=1)
                self.assertEqual(0, after.returncode, after.stdout + after.stderr)

    def test_equal_width_readers_cannot_exchange_review_fields(self):
        tick = chr(96)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gov = self.review_host(root)
            path = f"report{tick}phase.md"
            (root / path).write_text("# Review report\n\n**APPROVED**\n", encoding="utf-8")
            before = self.persistent_files(gov)
            malformed = self.review(root, report=path, reviewer=f"Team{tick} | Ada")
            self.assertEqual(2, malformed.returncode, malformed.stdout)
            problem = json.loads(malformed.stdout)
            self.assertEqual("command_refused", problem["code"])
            self.assertEqual("artifacts", problem["details"]["column"])
            self.assertEqual(before, self.persistent_files(gov))

            report = f"report{tick}ok{tick}.md"
            (root / report).write_text("# Review report\n\n**APPROVED**\n", encoding="utf-8")
            corrected = self.review(root, report=report, reviewer=f"  QA {tick}A|B{tick}  ")
            self.assertEqual(0, corrected.returncode, corrected.stdout + corrected.stderr)

    def test_force_refusal_keeps_review_and_obligations_bitwise_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gov = self.review_host(root)
            accepted = self.review(root)
            self.assertEqual(0, accepted.returncode, accepted.stderr + accepted.stdout)
            (root / "recheck[.md").write_text("# Review report\n\n**NEEDS_CHANGE**\n", encoding="utf-8")
            before = self.persistent_files(gov)
            refused = self.review(root, report="recheck[.md", result="NEEDS_CHANGE",
                                  args=("--force", "--record-only"))
            self.assertEqual(2, refused.returncode, refused.stdout)
            self.assertEqual("command_refused", json.loads(refused.stdout)["code"])
            self.assertEqual(before, self.persistent_files(gov))

    def test_balanced_quoted_review_with_notes_keeps_the_supported_row(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gov = self.review_host(root)
            reviewer = 'Code Reviewer "Ada"'
            report = "report[phase].md"
            (root / report).write_text(
                "# Review report\n\nunresolved_blockers=0\n", encoding="utf-8")
            accepted = self.review(root, report=report, reviewer=reviewer, result="APPROVED_WITH_NOTES")
            self.assertEqual(0, accepted.returncode, accepted.stderr + accepted.stdout)
            event = json.loads(accepted.stdout)
            self.assertTrue(event["evidence_row_written"])
            from governance_readers import scan_ledger_row
            row = (gov / "evidence-log.md").read_text("utf-8").splitlines()[-1]
            scan = scan_ledger_row(row)
            self.assertTrue(scan.consistent)
            self.assertEqual(11, len(scan.code_span_cells))
            self.assertEqual(reviewer, scan.code_span_cells[6])
            self.assertEqual("unresolved_blockers=0", scan.code_span_cells[-1])


class TriageEvidenceShapeTests(unittest.TestCase):
    def make_host(self, root):
        from tests.test_change_triage import _FIXTURE_TRACKER

        gov = root / ".governance"
        gov.mkdir()
        (gov / "plan-tracker.md").write_text(_FIXTURE_TRACKER, encoding="utf-8")
        (gov / "evidence-log.md").write_text("# Evidence\n", encoding="utf-8")
        return gov

    def command(self, root, *, fault=None):
        args = [
            "--project-root", str(root), "change-triage", "--task", "FIX-901",
            "--title", 'Quoted "field', "--priority", "P2", "--version", "未规划版本",
            "--reason", 'reason "open', "--acceptance", 'verify "artifact',
            "--files", "src/a[.py", "--demand-source", "machine-signal",
        ]
        if fault is None:
            argv = [str(_INFRA / "verify_workflow.py"), *args]
        else:
            # Change only the rendered row. CLI, intake, ledger and I/O are real.
            driver = """
import sys
sys.path.insert(0, sys.argv[1])
label = sys.argv[2]
sys.argv = ["verify_workflow.py", *sys.argv[3:]]
import change_triage
from verify_workflow import main

base = change_triage._evidence_row
def broken(*a, **kw):
    original = base(*a, **kw)
    row = original[0] if isinstance(original, tuple) else original
    old, new = {
        "quote": ("change-triage CLI", 'change-triage "CLI'),
        "empty": ("| 变更控制 |", "|   |"),
        "separator": ("change-triage CLI", "change|triage CLI"),
    }[label]
    assert row.count(old) == 1
    bad = row.replace(old, new, 1)
    return (bad, original[1]) if isinstance(original, tuple) else bad
change_triage._evidence_row = broken
sys.exit(main())
"""
            argv = ["-c", driver, str(_INFRA), fault, *args]
        return subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", *argv],
            cwd=root, capture_output=True,
        )

    def snapshot(self, directory):
        return {
            path.relative_to(directory): path.read_bytes() if path.is_file() else None
            for path in directory.rglob("*")
        }

    def test_malformed_rendered_triage_row_cannot_start_writing(self):
        for fault in ("quote", "empty", "separator"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                self.make_host(root)
                before = self.snapshot(root)
                call = self.command(root, fault=fault)
                self.assertEqual(2, call.returncode, call.stderr + call.stdout)
                result = json.loads(call.stdout)
                self.assertEqual("command_refused", result["code"])
                self.assertEqual("validation", result["disposition"])
                self.assertTrue(result["details"])
                self.assertTrue(result["remedy"])
                after = self.snapshot(root)
                self.assertEqual(before, {path: after.get(path) for path in before})
                # The native intake takes both runtime locks before row preparation.
                reusable_locks = {
                    Path(".governance/flow-unit-runtime.json.lock"),
                    Path(".governance/flow-unit-runtime.cas.lock"),
                }
                self.assertTrue(after.keys() - before.keys() <= reusable_locks)
                self.assertTrue(all(after[path] == b"" for path in after.keys() - before.keys()))
                replay = self.command(root, fault=fault)
                self.assertEqual(2, replay.returncode)
                self.assertEqual(call.stdout, replay.stdout)
                self.assertEqual(after, self.snapshot(root))

    def test_public_intake_preserves_text_and_legitimate_triage_row(self):
        from governance_readers import scan_ledger_row

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gov = self.make_host(root)
            call = self.command(root)
            self.assertEqual(0, call.returncode, call.stderr + call.stdout)
            output = json.loads(call.stdout)
            self.assertTrue(output["evidence_row_written"])
            record = json.loads((gov / "change-triage" / "FIX-901.json").read_bytes())
            self.assertEqual('Quoted "field', record["title"])
            self.assertEqual('reason "open', record["reason"])
            self.assertEqual('verify "artifact', record["acceptance"])
            row = (gov / "evidence-log.md").read_text("utf-8").splitlines()[-1]
            scan = scan_ledger_row(row)
            self.assertTrue(scan.consistent)
            self.assertEqual(10, len(scan.code_span_cells))
            self.assertEqual("TRIAGE-FIX-901", scan.code_span_cells[0])
