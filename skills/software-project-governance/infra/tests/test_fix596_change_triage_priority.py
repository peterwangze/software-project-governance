"""FIX-596: P3 persists through intake, Check 32 and priority analysis."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from checks.triage_domain import validate_triage_record


CLI = Path(__file__).resolve().parents[1] / "verify_workflow.py"


class ChangeTriagePriorityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.tracker = self.gov / "plan-tracker.md"
        self.tracker.write_text(
            "| 优先级 | ID | 事项 | 状态 |\n"
            "|---|---|---|---|\n"
            "| — | FIX-901 | Unranked task | 待处理 |\n"
            "| **P3** | FIX-903 | Deferred maintenance | 待处理 |\n"
            "| P2 | FIX-905 | Scheduled maintenance | 待处理 |\n",
            encoding="utf-8")

    def cli(self, *arguments):
        return subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(CLI),
             "--project-root", str(self.root), *arguments],
            cwd=self.root, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def intake(self, rank, *extra, source="machine-signal"):
        return self.cli("change-triage", "--task", "FIX-903", "--title",
                        "Deferred maintenance", "--priority", rank, "--version",
                        "未规划版本", "--files", "src/test.py", "--reason",
                        "Confirmed by a local check", "--demand-source", source,
                        "--acceptance", "Check the updated priority report", *extra)

    def test_native_intake_check_and_recommendation_retain_p3(self):
        tracker = self.tracker.read_bytes()
        result = self.intake("P3")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        record = json.loads((self.gov / "change-triage" / "FIX-903.json").read_bytes())
        self.assertEqual(record["priority"], "P3")
        self.assertEqual(record["analysis"]["priority_context"]["in_flight"]["P3"], 1)
        self.assertEqual(validate_triage_record(record), [])
        self.assertTrue(validate_triage_record(dict(record, priority="P4")))
        self.assertEqual(self.tracker.read_bytes(), tracker)

        report = self.cli("task-priority-analysis", "--force")
        self.assertEqual(report.returncode, 0, report.stderr + report.stdout)
        recommendations = report.stdout.split("## Recommended next", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(re.findall(r"^- .*?(FIX-\d+).*?\[(P\d)\]", recommendations, re.M),
                         [("FIX-905", "P2"), ("FIX-903", "P3"), ("FIX-901", "P9")])

    def test_p4_rejection_preserves_all_project_paths(self):
        def snapshot():
            return {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).digest()
                    if p.is_file() else None for p in self.root.rglob("*")}

        before = snapshot()
        result = self.intake("P4")
        self.assertEqual(result.returncode, 2)
        self.assertIn("P4", result.stderr)
        self.assertEqual(snapshot(), before)

    def test_user_named_intake_keeps_p1_floor(self):
        result = self.intake("P3", "--demand-basis", "DEC-286 explicitly requested this",
                             source="user-named")
        self.assertEqual(result.returncode, 2)
        self.assertIn("user-named", result.stdout)
        self.assertIn("P0/P1", result.stdout)
        self.assertFalse((self.gov / "change-triage" / "FIX-903.json").exists())
