"""FEAT-153 / D7 Windows CI slice tests (discovered by test_windows_*.py rule).

Cross-platform: exercises the new D7 entries from an unrelated working
directory under ``python -I`` on Windows-style paths, JSON/text output and the
fail-closed exit codes of ``dispatch check`` / ``context-burden``.

Run:
    python -m unittest test_windows_d7 -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO = _INFRA_DIR.parents[2]
CLI = _INFRA_DIR / "verify_workflow.py"


def _run(argv, cwd=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(CLI), *argv],
        cwd=str(cwd) if cwd else None,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=180, check=False,
    )


class WindowsD7CliTests(unittest.TestCase):
    def test_dispatch_check_runs_under_python_isolated_from_unrelated_cwd(self):
        with tempfile.TemporaryDirectory(prefix="spg-d7-win-") as host:
            result = _run(["dispatch", "check", "--workorder-type", "review",
                           "--role", "requirement-reviewer", "--gate", "G2",
                           "--format", "json"], cwd=host)
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["gate_check"], "ok")

    def test_dispatch_check_misdispatch_exit_2_on_windows(self):
        with tempfile.TemporaryDirectory(prefix="spg-d7-win-") as host:
            result = _run(["dispatch", "check", "--workorder-type", "review",
                           "--role", "design-reviewer", "--gate", "G2"],
                          cwd=host)
            self.assertEqual(result.returncode, 2)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "rejected")
            self.assertEqual(payload["signable_roles"], ["requirement-reviewer"])

    def test_context_burden_reads_windows_path_cost_report(self):
        report = {
            "call_accounting": {"tokens": {
                "input_uncached": {"known_sum": 100, "known_calls": 2, "unknown_calls": 0},
                "cache_read": {"known_sum": 200, "known_calls": 2, "unknown_calls": 0},
                "cache_write": {"known_sum": 0, "known_calls": 0, "unknown_calls": 2},
            }},
        }
        with tempfile.TemporaryDirectory(prefix="spg-d7-win-") as td:
            path = Path(td) / "cost report.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            result = _run(["context-burden", "--cost-report", str(path),
                           "--closed-transactions", "3", "--format", "json"],
                          cwd=td)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["level"], "medium")   # token 300 light, closed 3 medium
        self.assertIn("cache_creation", payload["missing_fields"])
        self.assertIn("tool_return_bytes", payload["missing_fields"])

    def test_context_burden_missing_file_exit_2_on_windows(self):
        with tempfile.TemporaryDirectory(prefix="spg-d7-win-") as td:
            result = _run(["context-burden", "--cost-report",
                           str(Path(td) / "missing.json")], cwd=td)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)

    def test_new_entry_scripts_start_under_python_isolated_help(self):
        for name in ("dispatch_check.py", "context_burden.py"):
            with self.subTest(entry=name), tempfile.TemporaryDirectory() as host:
                result = subprocess.run(
                    [sys.executable, "-I", str(_INFRA_DIR / name), "--help"],
                    cwd=host, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=120, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("ModuleNotFoundError", result.stderr)


if __name__ == "__main__":
    unittest.main()
