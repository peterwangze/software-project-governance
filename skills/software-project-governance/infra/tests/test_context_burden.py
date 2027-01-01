"""FEAT-153 / D7 — ``context-burden``: light/medium/heavy machine signal.

Covers the input contract (D0-collected fields plus the M5.8 session
self-report closed-transaction count, which is not a D0 field), fixed
thresholds and their boundaries, missing-field degradation (cache_creation
missing/excluded, never estimated), the D0 action-cost / cost-report extraction
shapes, the CLI contract and Python 3.9 syntax compatibility.

Run:
    python -m unittest skills/software-project-governance/infra/tests/test_context_burden.py -v
"""

from __future__ import annotations

import ast
import gzip
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import context_burden as cb  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


def _field(value=None, available=True):
    return {"available": available, "value": value, "source": "test"}


def _fields(**overrides):
    base = {
        "input_uncached": _field(100000),
        "cache_read": _field(1000000),
        "cache_creation": _field(None, available=False),
        "tool_return_bytes": _field(None, available=False),
        "closed_transactions": _field(None, available=False),
    }
    base.update(overrides)
    return base


class ThresholdTests(unittest.TestCase):
    def test_thresholds_are_the_d7_calibrated_constants(self):
        self.assertEqual(cb.THRESHOLD_VERSION, "d7-context-burden/1")
        self.assertEqual(cb.THRESHOLDS["token_pressure"]["light_max"], 3000000)
        self.assertEqual(cb.THRESHOLDS["token_pressure"]["medium_max"], 25000000)
        self.assertEqual(cb.THRESHOLDS["tool_return_bytes"]["light_max"], 225000)
        self.assertEqual(cb.THRESHOLDS["tool_return_bytes"]["medium_max"], 700000)
        self.assertEqual(cb.THRESHOLDS["closed_transactions"]["light_max"], 2)
        self.assertEqual(cb.THRESHOLDS["closed_transactions"]["medium_max"], 5)

    def test_token_boundaries(self):
        cases = [
            (0, "light"), (3000000, "light"), (3000001, "medium"),
            (25000000, "medium"), (25000001, "heavy"),
        ]
        for total, expected in cases:
            with self.subTest(total=total):
                payload = cb.evaluate_signal(_fields(
                    input_uncached=_field(0),
                    cache_read=_field(total)))
                self.assertEqual(payload["level"], expected)
                self.assertEqual(payload["dimensions"]["token_pressure"]["value"], total)

    def test_tool_return_boundaries(self):
        for value, expected in ((0, "light"), (225000, "light"), (225001, "medium"),
                                (700000, "medium"), (700001, "heavy")):
            with self.subTest(value=value):
                payload = cb.evaluate_signal(_fields(
                    input_uncached=_field(None, available=False),
                    cache_read=_field(None, available=False),
                    tool_return_bytes=_field(value)))
                self.assertEqual(payload["level"], expected)

    def test_closed_transaction_boundaries(self):
        for value, expected in ((0, "light"), (2, "light"), (3, "medium"),
                                (5, "medium"), (6, "heavy")):
            with self.subTest(value=value):
                payload = cb.evaluate_signal(_fields(
                    input_uncached=_field(None, available=False),
                    cache_read=_field(None, available=False),
                    closed_transactions=_field(value)))
                self.assertEqual(payload["level"], expected)

    def test_heaviest_available_dimension_wins(self):
        payload = cb.evaluate_signal(_fields(
            input_uncached=_field(10), cache_read=_field(10),
            tool_return_bytes=_field(100), closed_transactions=_field(9)))
        self.assertEqual(payload["level"], "heavy")
        self.assertEqual(payload["dimensions"]["token_pressure"]["level"], "light")
        self.assertEqual(payload["dimensions"]["tool_return_bytes"]["level"], "light")
        self.assertEqual(payload["dimensions"]["closed_transactions"]["level"], "heavy")


class MissingFieldTests(unittest.TestCase):
    def test_missing_cache_creation_is_disclosed_and_excluded_from_token_total(self):
        payload = cb.evaluate_signal(_fields(
            input_uncached=_field(100), cache_read=_field(200),
            cache_creation=_field(None, available=False)))
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["dimensions"]["token_pressure"]["value"], 300)
        self.assertEqual(payload["dimensions"]["token_pressure"]["inputs_used"],
                         ["input_uncached", "cache_read"])
        self.assertIn("cache_creation", payload["missing_fields"])
        self.assertTrue(any("cache_creation" in note for note in payload["notes"]))
        self.assertNotIn("cache_creation", payload["dimensions"]["token_pressure"]["inputs_used"])

    def test_available_cache_creation_enters_the_token_total(self):
        payload = cb.evaluate_signal(_fields(
            input_uncached=_field(100), cache_read=_field(200),
            cache_creation=_field(50)))
        self.assertEqual(payload["dimensions"]["token_pressure"]["value"], 350)
        self.assertEqual(payload["dimensions"]["token_pressure"]["inputs_used"],
                         ["input_uncached", "cache_read", "cache_creation"])

    def test_missing_one_token_component_excludes_the_token_dimension(self):
        payload = cb.evaluate_signal(_fields(
            input_uncached=_field(None, available=False),
            cache_read=_field(500),
            closed_transactions=_field(3)))
        dim = payload["dimensions"]["token_pressure"]
        self.assertFalse(dim["included"])
        self.assertIsNone(dim["level"])
        self.assertEqual(payload["level"], "medium")  # closed transactions 3
        self.assertIn("input_uncached", payload["missing_fields"])

    def test_all_fields_missing_degrades_to_unknown_not_fabricated(self):
        payload = cb.evaluate_signal({
            name: _field(None, available=False)
            for name in ("input_uncached", "cache_read", "cache_creation",
                         "tool_return_bytes", "closed_transactions")
        })
        self.assertEqual(payload["status"], "insufficient_input")
        self.assertEqual(payload["level"], "unknown")
        self.assertEqual(set(payload["missing_fields"]), {
            "input_uncached", "cache_read", "cache_creation",
            "tool_return_bytes", "closed_transactions"})
        self.assertTrue(all(not d["included"] for d in payload["dimensions"].values()))


class CostReportExtractionTests(unittest.TestCase):
    def test_call_accounting_shape_and_missing_cache_write(self):
        report = {
            "call_accounting": {"tokens": {
                "input_uncached": {"known_sum": 120, "known_calls": 10, "unknown_calls": 1},
                "cache_read": {"known_sum": 950, "known_calls": 9, "unknown_calls": 2},
                "cache_write": {"known_sum": 0, "known_calls": 0, "unknown_calls": 11},
            }},
        }
        fields = cb._parse_cost_report_tokens(report)
        self.assertTrue(fields["input_uncached"]["available"])
        self.assertEqual(fields["input_uncached"]["value"], 120)
        self.assertTrue(fields["cache_read"]["available"])
        self.assertEqual(fields["cache_read"]["value"], 950)
        self.assertFalse(fields["cache_creation"]["available"])
        self.assertIn("known_calls=0", fields["cache_creation"]["reason"])

    def test_legacy_totals_shape_has_no_cache_creation(self):
        report = {"totals": {"tokens": {"in": 11, "cache_read": 22, "out": 33}}}
        fields = cb._parse_cost_report_tokens(report)
        self.assertEqual(fields["input_uncached"]["value"], 11)
        self.assertEqual(fields["cache_read"]["value"], 22)
        self.assertFalse(fields["cache_creation"]["available"])
        self.assertNotIn("out", json.dumps(fields))  # output token never enters

    def test_action_cost_without_closed_transactions_discloses_both_missing(self):
        payload = {
            "governance_cost_report": {
                "call_accounting": {"tokens": {
                    "input_uncached": {"known_sum": 4000000, "known_calls": 1, "unknown_calls": 0},
                    "cache_read": {"known_sum": 0, "known_calls": 1, "unknown_calls": 0},
                    "cache_write": {"known_sum": 0, "known_calls": 0, "unknown_calls": 1},
                }},
            },
            "tool_return_bytes": {"available": True, "text_bytes_total": 1000},
        }
        fields = cb._extract_from_action_cost(payload)
        result = cb.evaluate_signal(fields)
        self.assertEqual(result["level"], "medium")
        self.assertIn("cache_creation", result["missing_fields"])
        self.assertIn("closed_transactions", result["missing_fields"])
        self.assertNotIn("closed_transactions", result["dimensions"]["closed_transactions"]["inputs_used"])

    def test_action_cost_extraction_reads_tool_bytes_and_discloses_missing(self):
        payload = {
            "governance_cost_report": {
                "call_accounting": {"tokens": {
                    "input_uncached": {"known_sum": 10, "known_calls": 1, "unknown_calls": 0},
                    "cache_read": {"known_sum": 20, "known_calls": 1, "unknown_calls": 0},
                    "cache_write": {"known_sum": 0, "known_calls": 0, "unknown_calls": 1},
                }},
            },
            "tool_return_bytes": {"available": True, "text_bytes_total": 777},
        }
        fields = cb._extract_from_action_cost(payload)
        self.assertEqual(fields["tool_return_bytes"]["value"], 777)
        self.assertFalse(fields["cache_creation"]["available"])
        result = cb.evaluate_signal(fields)
        self.assertEqual(result["dimensions"]["token_pressure"]["value"], 30)
        self.assertIn("cache_creation", result["missing_fields"])

    def test_action_cost_unavailable_tool_bytes_reported_missing(self):
        payload = {"governance_cost_report": {}, "tool_return_bytes": {"available": False}}
        fields = cb._extract_from_action_cost(payload)
        self.assertFalse(fields["tool_return_bytes"]["available"])
        self.assertFalse(fields["input_uncached"]["available"])

    def test_gzip_cost_report_file_is_read(self):
        report = {"totals": {"tokens": {"in": 5, "cache_read": 6}}}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "report.json.gz"
            with gzip.open(str(path), "wb") as handle:
                handle.write(json.dumps(report).encode("utf-8"))
            loaded = cb._load_json_file(str(path))
        self.assertEqual(loaded["totals"]["tokens"]["in"], 5)


class CliTests(unittest.TestCase):
    def _run(self, *args):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, str(CLI), "context-burden", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=120, check=False)

    def test_cli_json_from_explicit_d0_fields(self):
        result = self._run("--input-uncached", "100", "--cache-read", "200",
                           "--closed-transactions", "4", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "context-burden/1")
        self.assertEqual(payload["level"], "medium")       # token 300 light, closed 4 medium
        self.assertEqual(payload["status"], "ok")
        self.assertIn("cache_creation", payload["missing_fields"])
        self.assertIn("tool_return_bytes", payload["missing_fields"])
        self.assertEqual(payload["inputs"]["closed_transactions"]["source"],
                         "cli --closed-transactions")

    def test_cli_text_output(self):
        result = self._run("--input-uncached", "3000001", "--cache-read", "0",
                           "--format", "text")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("level: medium", result.stdout)
        self.assertIn("cache_creation", result.stdout)

    def test_cli_missing_file_exits_2(self):
        result = self._run("--cost-report", "definitely-not-here.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)

    def test_cli_negative_number_exits_2(self):
        result = self._run("--closed-transactions", "-1")
        self.assertEqual(result.returncode, 2)

    def test_cli_mutually_exclusive_sources(self):
        result = self._run("--cost-report", "a.json", "--action-cost", "b.json")
        self.assertEqual(result.returncode, 2)


class Python39Tests(unittest.TestCase):
    def test_module_parses_as_python39_and_imports_stdlib_only(self):
        source = (_INFRA_DIR / "context_burden.py").read_text(encoding="utf-8")
        tree = ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("zip(strict=", source)
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertTrue(imported <= {"__future__", "argparse", "gzip", "json",
                                     "sys", "pathlib"}, imported)
        self.assertNotIn("verify_workflow", imported)

    def test_new_test_module_is_python39_parseable(self):
        source = (_HERE / "test_context_burden.py").read_text(encoding="utf-8")
        ast.parse(source, feature_version=(3, 9))
        tree = ast.parse(source, feature_version=(3, 9))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "zip"):
                self.assertFalse(any(k.arg == "strict" for k in node.keywords))
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write_text"):
                self.assertFalse(any(k.arg == "newline" for k in node.keywords))


if __name__ == "__main__":
    unittest.main()
