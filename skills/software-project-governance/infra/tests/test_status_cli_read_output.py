"""Public read commands preserve JSON values through native stdout pipes."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


_INFRA = Path(__file__).resolve().parents[1]
_CLI = _INFRA / "verify_workflow.py"
_GOAL = "检查读面✅保留中文和🧪"
_ACCEPTANCE = "与业务原字相同"
_READ_COMMANDS = ("gates", "governance-context")


class ReadOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_env = {
            key: value for key, value in os.environ.items()
            if key.upper() not in {"PYTHONIOENCODING", "PYTHONUTF8"}
        }
        cls.default_codec = subprocess.check_output(
            [sys.executable, "-B", "-c", "import sys; print(sys.stdout.encoding)"],
            env=cls.base_env, timeout=20,
        ).decode("ascii").strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="status-read-output-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "plan-tracker.md").write_text("# Plan Tracker\n", encoding="utf-8")

    def cli(self, *args, stdout_setting=None):
        env = dict(self.base_env)
        if stdout_setting is not None:
            env["PYTHONIOENCODING"] = stdout_setting
        return subprocess.run(
            [sys.executable, "-B", str(_CLI), "--project-root", str(self.root), *args],
            cwd=self.root, env=env, capture_output=True, timeout=45,
        )

    def snapshot(self):
        return {path.relative_to(self.root): path.read_bytes() if path.is_file() else None
                for path in self.root.rglob("*")}

    def start(self, unit, *, goal=_GOAL, tier="inner", gate="G6"):
        result = self.cli("loop", "start", "--unit", unit, "--tier", tier, "--gate", gate,
                          "--goal", goal, "--acceptance", _ACCEPTANCE, stdout_setting="utf-8:strict")
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))

    def read_on_pipes(self, *args, exit_code):
        before = self.snapshot()
        control = self.cli(*args, stdout_setting="utf-8:strict")
        self.assertEqual(control.returncode, exit_code, control.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(control.stderr, b"")
        view = json.loads(control.stdout.decode("utf-8"))
        for name, setting, codec in (("default pipe", None, self.default_codec),
                                     ("GBK strict", "gbk:strict", "gbk"),
                                     ("GBK replace", "gbk:replace", "gbk")):
            with self.subTest(command=args, mode=name):
                result = self.cli(*args, stdout_setting=setting)
                self.assertEqual(result.returncode, exit_code, result.stderr.decode("utf-8", errors="replace"))
                self.assertEqual(result.stderr, b"")
                self.assertEqual(json.loads(result.stdout.decode(codec)), view)
                self.assertEqual(json.loads(result.stdout.decode("utf-8", errors="replace")), view)
        self.assertEqual(self.snapshot(), before)
        return view

    def test_native_units_keep_unicode_and_existing_filters(self):
        self.start("read-first")
        self.start("read-other", goal="另一项普通中文工作", tier="setup", gate="G1")
        gates = self.read_on_pipes("gates", exit_code=0)
        context = self.read_on_pipes("governance-context", exit_code=0)
        self.assertEqual(gates["state"], "ready")
        self.assertEqual(context["state"], "ready")
        self.assertEqual(gates["units"], context["units"])
        self.assertEqual(context["summary"]["total_units"], 2)
        units = {unit["flow_unit_id"]: unit for unit in gates["units"]}
        first = units["read-first"]
        self.assertEqual((first["goal"], first["acceptance"], first["gate_id"]), (_GOAL, _ACCEPTANCE, "G6"))
        self.assertEqual(units["read-other"]["goal"], "另一项普通中文工作")
        hit = self.read_on_pipes("gates", "--unit", "read-first", exit_code=0)
        self.assertEqual((hit["state"], hit["units"]), ("ready", [first]))
        miss = self.read_on_pipes("gates", "--unit", "no-such-unit", exit_code=2)
        self.assertEqual((miss["state"], miss["units"]), ("ready", []))

    def test_plain_chinese_survives_both_native_json_consumers(self):
        goal = "驗收運輸排程"
        self.start("shipping", goal=goal)
        for command in _READ_COMMANDS:
            view = self.read_on_pipes(command, exit_code=0)
            unit, = view["units"]
            self.assertEqual((view["state"], unit["goal"], unit["acceptance"]),
                             ("ready", goal, _ACCEPTANCE))

    def test_empty_and_damaged_runtime_keep_distinct_exit_codes(self):
        for command in _READ_COMMANDS:
            empty = self.read_on_pipes(command, exit_code=0)
            self.assertEqual((empty["state"], empty["units"]), ("empty", []))
            self.assertIn("No work units recorded", empty["message"])
            if command == "governance-context":
                self.assertEqual(empty["summary"]["total_units"], 0)
        (self.gov / "flow-unit-runtime.json").write_bytes(b"{")
        for command in _READ_COMMANDS:
            invalid = self.read_on_pipes(command, exit_code=2)
            self.assertEqual((invalid["state"], invalid["units"]), ("invalid", []))
            self.assertIn("Cannot read flow-unit-runtime.json", invalid["message"])

    def test_missing_original_review_keeps_unicode_even_on_exit_two(self):
        self.start("read-signed")
        source = self.root / "review-source.md"
        original = "已有的实际审查。\n\n审查结论：APPROVED\n"
        source.write_text(original, encoding="utf-8")
        receipt = self.cli("review-record", "--task", "read-signed", "--unit", "read-signed", "--gate", "G6",
                           "--round", "0", "--result", "APPROVED", "--report", source.name,
                           "--reviewer", "Code Reviewer", stdout_setting="utf-8:strict")
        self.assertEqual(receipt.returncode, 0, receipt.stderr.decode("utf-8", errors="replace"))
        self.assertTrue(json.loads(receipt.stdout)["artifacts"]["gate_applied"])
        source.unlink()
        for command in _READ_COMMANDS:
            view = self.read_on_pipes(command, exit_code=2)
            self.assertEqual(view["state"], "invalid")
            self.assertIn("unverifiable evidence", view["message"])
            unit, = view["units"]
            self.assertEqual((unit["goal"], unit["runtime_status"]), (_GOAL, "unverified"))
        source.write_text(original, encoding="utf-8")
        restored = self.read_on_pipes("governance-context", exit_code=0)
        self.assertEqual(restored["state"], "ready")

    def test_existing_python_callables_work_with_an_in_memory_stream(self):
        module_dir = str(_INFRA)
        sys.path.insert(0, module_dir)
        self.addCleanup(sys.path.remove, module_dir)
        from unittest.mock import patch
        from verify_workflow import cmd_gates, cmd_governance_context
        import workflow_project_roots

        self.start("read-first")
        with patch.object(workflow_project_roots, "HOST_PROJECT_ROOT", self.root):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                cmd_gates(argparse.Namespace(unit="read-first", gate_id="g6"))
            unit, = json.loads(stream.getvalue())["units"]
            self.assertEqual(unit["goal"], _GOAL)

            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                cmd_governance_context(argparse.Namespace(fixture=None))
            self.assertEqual(json.loads(stream.getvalue())["units"], [unit])
