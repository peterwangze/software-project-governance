"""Regression coverage for shared CLI options and opt-in machine output."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_INFRA))

import governance_check_cli
import governance_store
import registry
import task_row_update
import web_console
import workflow_cli


class SharedOutputFormatTests(unittest.TestCase):
    def _parsers(self, parser):
        yield parser
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child in action.choices.values():
                    yield from self._parsers(child)

    def _invoke(self, argv, handler):
        output = io.StringIO()
        diagnostics = io.StringIO()
        with patch.object(registry, "load_handler", return_value=handler):
            with redirect_stdout(output), redirect_stderr(diagnostics):
                code = workflow_cli.main(argv)
        return int(code or 0), output.getvalue(), diagnostics.getvalue()

    def test_every_registered_command_and_nested_action_accepts_the_format_option(self):
        parser, subparsers = workflow_cli.build_runtime_parser()
        self.assertTrue(set(registry.command_keys()).issubset(subparsers.choices))
        for item in self._parsers(parser):
            with self.subTest(command=item.prog):
                self.assertEqual(set(item._option_string_actions["--format"].choices), {"json", "text"})

    def test_json_fallback_contains_utf8_output_and_preserves_exit_code(self):
        def handler(args):
            self.assertEqual(args._cli_format, "json")
            print("已完成 ✅")
            print("notice", file=sys.stderr)
            return 4

        for argv in (["--format", "json", "verify"], ["verify", "--format=json"]):
            code, output, diagnostics = self._invoke(argv, handler)
            self.assertEqual(code, 4)
            self.assertEqual(diagnostics, "notice\n")
            self.assertEqual(json.loads(output), {
                "schema": "governance-cli/1", "command": "verify", "ok": False,
                "exit_code": 4, "output": "已完成 ✅\n",
            })

    def test_nested_output_format_keeps_native_document_and_last_selection(self):
        def handler(args):
            self.assertEqual(args._cli_format, "json")
            print('{"marker": "✅", "native": true}')
            return 2

        code, output, _ = self._invoke(
            ["--format", "text", "loop", "--format=text", "budget", "--format=json"], handler,
        )
        self.assertEqual(code, 2)
        self.assertEqual(output, '{"marker": "✅", "native": true}\n')

    def test_default_text_is_not_reformatted(self):
        def handler(args):
            self.assertIsNone(args._cli_format)
            print("legacy text")
            return 3

        self.assertEqual(self._invoke(["verify"], handler), (3, "legacy text\n", ""))

    def test_unexpected_error_has_machine_diagnostic_and_trace(self):
        def handler(_args):
            raise RuntimeError("deliberate test exception")

        code, output, _ = self._invoke(["verify", "--format", "json"], handler)
        self.assertEqual(code, 1)
        expected = json.loads(output)
        self.assertEqual(expected["code"], "internal_error")
        self.assertIn("deliberate test exception", expected["details"]["traceback"])

    def test_native_health_report_counts_issues_from_the_engine(self):
        def engine(_args):
            governance_check_cli.emit_health_issue("2", "WARN", "风险 ✅", location="risk-log.md")
            print("This line contains [FAIL] but came from an ordinary print.")
            return 7

        output = io.StringIO()
        with patch.object(governance_check_cli, "_run_full_engine_checks", side_effect=engine):
            with redirect_stdout(output):
                result = workflow_cli.main(["check-governance", "--format=json", "--fail-on-issues"])
        self.assertEqual(result, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["summary"]["issues_count"], 7)
        self.assertEqual(report["first_issues"], [{
            "severity": "WARN", "check": "2", "message": "风险 ✅", "location": "risk-log.md",
        }])

    def test_delivery_contract_failures_keep_text_and_native_check_provenance(self):
        from health_delivery_sections import section_18e_acceptance, section_18f_quality_budget

        check_result = {
            "required_tasks": ["FIX-123"],
            "issues": ["contract artifact missing"],
            "entries": [{"status": "FAIL", "task_id": "FIX-123", "issues": ["wrong schema"]}],
        }
        for check_id, section in (("18e", section_18e_acceptance), ("18f", section_18f_quality_budget)):
            with self.subTest(check=check_id):
                function = lambda args: section(lambda: check_result)
                status, output, _ = self._invoke(["verify"], function)
                self.assertEqual(status, 2)
                self.assertIn("│  [FAIL] contract artifact missing\n", output)
                self.assertIn("│  [FAIL] FIX-123: wrong schema\n", output)

                check_args = ("check-governance", "--format=json", "--fail-on-issues")
                with patch.object(governance_check_cli, "_run_full_engine_checks", side_effect=function):
                    status, output, _ = self._invoke(check_args, governance_check_cli.cmd_check_governance)
                self.assertEqual(status, 1)
                payload = json.loads(output)
                self.assertEqual(payload["summary"]["issues_count"], 2)
                self.assertEqual(payload["first_issues"], [
                    {"severity": "FAIL", "check": check_id, "message": "contract artifact missing",
                     "location": None},
                    {"severity": "FAIL", "check": check_id, "message": "FIX-123: wrong schema",
                     "location": None},
                ])

    def test_bootstrap_invalid_budget_is_json_for_both_option_positions(self):
        for args in (
            ("--format=json", "governance-bootstrap", "--budget-ms", "not-a-number"),
            ("governance-bootstrap", "--budget-ms", "not-a-number", "--format=json"),
        ):
            with self.subTest(args=args):
                completed = self._subprocess(*args)
                self.assertEqual(completed.returncode, 2)
                self.assertIn("invalid int value", completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertEqual(payload["command"], "governance-bootstrap")
                self.assertEqual(payload["exit_code"], 2)

    def test_bootstrap_help_is_machine_wrapped_without_changing_legacy_help(self):
        legacy = self._subprocess("governance-bootstrap", "--help")
        machine = self._subprocess("governance-bootstrap", "--format=json", "--help")
        self.assertEqual(legacy.returncode, 0)
        self.assertEqual(machine.returncode, 0)
        self.assertTrue(legacy.stdout.startswith("usage:"))
        self.assertEqual(json.loads(machine.stdout)["output"], legacy.stdout)

    def _web_console_entry(self, argv, *, with_dependencies, code):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = web_console._web_console_paths(product_root=root)
            paths["web_dir"].mkdir()
            paths["package_json"].write_text("{}", encoding="utf-8")
            if with_dependencies:
                paths["node_modules"].mkdir()

            def child(command, *, stdout, stderr, **_kwargs):
                self.assertIs(stdout, sys.stderr)
                self.assertEqual(stderr, subprocess.STDOUT)
                stdout.write("child output: " + command[1] + "\n")
                return SimpleNamespace(returncode=code)

            def handler(args):
                return web_console.cmd_web_console(
                    args,
                    host_root=lambda: root,
                    product_root=lambda: root,
                    install_timeout=lambda: 1,
                    display_path=str,
                    web_console_is_live=lambda _url: False,
                    web_console_paths=lambda: paths,
                    web_console_probe=lambda _url: {"state": "not_running"},
                    web_console_url=lambda _host, _port: "http://127.0.0.1:5173/",
                    write_web_console_process=lambda _paths, _process: None,
                    open_browser=lambda _url: None,
                    now=None,
                )

            with patch.object(web_console.shutil, "which", return_value="stub-npm"), \
                 patch.object(web_console.os, "execvpe", side_effect=AssertionError("exec must not replace CLI")), \
                 patch.object(web_console.subprocess, "run", side_effect=child) as child_call:
                result = self._invoke(argv, handler)
            child_call.assert_called_once()
        return result

    def test_web_console_install_logs_only_to_stderr_in_json_mode(self):
        code, output, logs = self._web_console_entry(
            ["web-console", "--format=json", "--start", "--install", "--fail-on-issues"],
            with_dependencies=False, code=7,
        )
        self.assertEqual(code, 7)
        self.assertEqual(logs, "child output: install\n")
        payload = json.loads(output)
        self.assertEqual(payload["exit_code"], 7)
        self.assertIn("npm install exited 7", payload["output"])

    def test_web_console_foreground_waits_for_child_before_returning_json(self):
        code, output, logs = self._web_console_entry(
            ["web-console", "--format=json", "--start", "--foreground"],
            with_dependencies=True, code=9,
        )
        self.assertEqual(code, 9)
        self.assertIn("child output: run\n", logs)
        payload = json.loads(output)
        self.assertEqual(payload["exit_code"], 9)
        self.assertIn("foreground process exited (9)", payload["output"])

    def _subprocess(self, *argv):
        environment = {**os.environ, "GOVERNANCE_ENFORCEMENT": "off"}
        return subprocess.run([sys.executable, "-I", "-X", "utf8", str(_INFRA / "verify_workflow.py"), *argv],
                              capture_output=True, encoding="utf-8", timeout=30, env=environment)

    def test_enforcement_is_native_json_and_legacy_stderr_is_preserved(self):
        legacy = self._subprocess("enforcement-check")
        machine = self._subprocess("--format", "json", "enforcement-check")
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertEqual(machine.returncode, legacy.returncode, machine.stderr)
        self.assertEqual(json.loads(machine.stdout), json.loads(legacy.stdout))
        self.assertEqual(machine.stderr, legacy.stderr)

    def test_write_guard_management_refusal_retains_exit_and_exposes_reason(self):
        args = ("governance-write-guard", "--activate-block", "invalid-family")
        legacy = self._subprocess(*args)
        machine = self._subprocess(*args, "--format=json")
        self.assertEqual(legacy.returncode, 2, legacy.stderr)
        self.assertEqual(machine.returncode, legacy.returncode, machine.stderr)
        self.assertIn("[REFUSED]", legacy.stderr)
        report = json.loads(machine.stdout)
        self.assertEqual(report["code"], "unknown_family")
        self.assertEqual(report["disposition"], "validation")
        self.assertIn("invalid-family", report["cause"])
        self.assertTrue(report["remedy"])


class SharedArgumentShapeTests(unittest.TestCase):
    def test_ref_pair_delimiters_preserve_a_url_with_additional_delimiters(self):
        url = "https://example.test/path?k=v"
        for delimiter in ("=", ":"):
            values = [f"url{delimiter}{url}"]
            self.assertEqual(list(task_row_update._parse_refs(values)), governance_store._parse_refs(values))
            self.assertEqual(task_row_update._parse_refs(values)[0].value, url)

    def test_files_share_help_and_report_other_shape_differences(self):
        _, subparsers = workflow_cli.build_runtime_parser()
        help_by_command = {}
        for key in ("change-triage", "agent-locks-acquire", "locks-extend"):
            help_by_command[key] = subparsers.choices[key]._option_string_actions["--files"].help
        self.assertEqual(len(set(help_by_command.values())), 1, help_by_command)

        shapes = {}
        for command, parser in subparsers.choices.items():
            for name, action in parser._option_string_actions.items():
                if name.startswith("--") and name not in ("--help", "--format", "--refs"):
                    shape = (type(action).__name__, action.nargs, action.required,
                             getattr(action.type, "__name__", None), tuple(action.choices or ()))
                    shapes.setdefault(name, {}).setdefault(shape, []).append(command)
        differences = {name: variants for name, variants in sorted(shapes.items()) if len(variants) > 1}
        self.assertIn("--task", differences)
        if os.environ.get("GOVERNANCE_REPORT_ARGUMENT_SHAPES") == "1":
            for name, variants in differences.items():
                print(name, " | ".join(f"{shape}: {', '.join(commands)}" for shape, commands in variants.items()))


if __name__ == "__main__":
    unittest.main()
