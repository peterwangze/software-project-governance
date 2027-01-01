"""Guard tests for infra/cli_diagnostics.py — REL-108 S1a diagnostic envelope.

The slice's contract (design-0.102.1 §S1a, §K1):

  - every expected refusal leaves the CLI as ONE envelope with
    ``code``/``disposition``/``cause``/``remedy``/``details`` (plus the
    unchanged string ``error``), and the per-family exit-code ladders keep
    exactly the 0.102.0 values (a literal golden table, not a mirror
    compared with itself);
  - exceptions that escape the existing command exits are NOT re-shaped:
    traceback + exit 1;
  - the closed ``DIAGNOSTIC_CODES`` table has three pairwise-disjoint
    segments (existing string codes / the eight L0 codes / the new codes),
    and both literal-driven and constant-driven codes are inventoried;
  - no source site outside ``cli_diagnostics`` hand-builds a refusal
    payload (per-site exemption set, see ``RendererBypassGuardTest``).
"""

import ast
import contextlib
import hashlib
import importlib
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import cli_diagnostics as cd  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import registry  # noqa: E402
from contracts import (  # noqa: E402
    ERROR_CODE_DISPOSITIONS,
    ERROR_DISPOSITIONS,
    RESULT_OK,
)

CLI = _INFRA_DIR / "verify_workflow.py"

#: Frozen 0.102.0 ladders — literal values, NOT read from the mirror or the
#: source module, so a drift on either side turns this red.
GOLDEN_TASK_ROW_UPDATE = {
    "ok": 0,                       # replay is code "ok" → 0
    "schema_violation": 3,
    "cross_record_violation": 3,
    "illegal_transition": 3,
    "schema_version_unsupported": 3,
    "revision_conflict": 4,
    "operation_id_conflict": 4,
    "lock_contention": 5,
    "manual_intervention": 6,
}
GOLDEN_GOVERNANCE_STORE = {
    "schema_violation": 2,
    "cross_record_violation": 2,
    "illegal_transition": 2,
    "schema_version_unsupported": 2,
    "revision_conflict": 2,
    "operation_id_conflict": 2,
    "lock_contention": 3,
    "manual_intervention": 2,
}
GOLDEN_ENFORCEMENT = {"ALLOW": 0, "HARD_BLOCK": 2, "THROTTLE": 3, "STALE_NOTICE": 4}
GOLDEN_LOOP = {"command_refused": 2, "loop_binding": 2, "mystery": 2, "ok": 0}


def _run_script(script, args, cwd, env_extra=None, timeout=180):
    # FIX-695: CLI children run against temporary project roots; inherited
    # GIT_* redirection must not reach them or their hook/git subprocesses.
    env = clean_git_env()
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    env.pop("GOVERNANCE_CLI_TRACEBACK", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=timeout,
    )


def _run_cli(args, cwd, env_extra=None, timeout=180):
    return _run_script(CLI, args, cwd, env_extra=env_extra, timeout=timeout)


def _envelope_from(stdout, stderr=""):
    try:
        payload = json.loads(stdout)
    except ValueError:
        raise AssertionError(
            "stdout is not one JSON document: {0!r}; stderr={1!r}".format(
                stdout, stderr))
    for key in ("error", "code", "disposition", "cause", "remedy", "details"):
        if key not in payload:
            raise AssertionError("missing envelope key {0!r}: {1!r}".format(key, payload))
    if not isinstance(payload["error"], str):
        raise AssertionError("error must stay a string: {0!r}".format(payload["error"]))
    if not isinstance(payload["details"], dict):
        raise AssertionError("details must be an object: {0!r}".format(payload["details"]))
    return payload


def _plan_table(task="FIX-999", state="🔄 进行中"):
    return (
        "| 优先级 | ID | 描述 | 依据 | 版本 | 执行面与验收 | 状态 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| **P1** | {0} | desc | TRIAGE-{0} | 0.86.0 | acceptance | {1} |\n"
    ).format(task, state)


def _git_repo(root: Path):
    env = clean_git_env()
    for args in (["init", "-q"], ["config", "user.email", "dev@example.invalid"],
                 ["config", "user.name", "dev"]):
        subprocess.run(["git", *args], cwd=str(root), check=True,
                       capture_output=True, env=env)
    (root / "doc.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(root), check=True,
                   capture_output=True, env=env)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=str(root), check=True,
                   capture_output=True, env=env)


class EnvelopeShapeTest(unittest.TestCase):
    def test_refused_builds_the_shared_envelope(self):
        payload = cd.refused("boom")
        self.assertEqual(
            set(payload),
            {"error", "code", "disposition", "cause", "remedy", "details"})
        self.assertEqual(payload["error"], "boom")
        self.assertEqual(payload["cause"], "boom")
        self.assertEqual(payload["code"], "command_refused")
        self.assertEqual(payload["disposition"], "validation")
        self.assertTrue(payload["remedy"])
        self.assertEqual(payload["details"], {})

    def test_refused_keeps_a_given_code_and_cause_key(self):
        payload = cd.refused("boom", code="loop_binding",
                             cause="because", remedy="do x",
                             cause_key="unit_not_found", extra=1)
        self.assertEqual(payload["code"], "loop_binding")
        self.assertEqual(payload["disposition"], "validation")
        self.assertEqual(payload["cause"], "because")
        self.assertEqual(payload["remedy"], "do x")
        self.assertEqual(payload["details"], {"cause_key": "unit_not_found"})
        self.assertEqual(payload["extra"], 1)

    def test_reserved_envelope_keys_cannot_be_overridden(self):
        # Named parameters (code/cause/remedy/details) are already protected
        # by Python's signature; ``error``/``disposition`` arrive via
        # ``**extra`` and must be refused explicitly (CR0-12).
        for key in ("error", "disposition"):
            self.assertIn(key, cd.RESERVED_ENVELOPE_KEYS)
            with self.assertRaises(ValueError) as caught:
                cd.refused("boom", **{key: "hijack"})
            self.assertIn("reserved envelope keys", str(caught.exception))
            self.assertIn(key, str(caught.exception))
        self.assertEqual(set(cd.RESERVED_ENVELOPE_KEYS),
                         {"error", "code", "disposition", "cause", "remedy",
                          "details"})

    def test_ok_is_the_success_result_code_not_a_refusal(self):
        with self.assertRaises(ValueError) as caught:
            cd.refused("boom", code=RESULT_OK)
        self.assertIn("success result code", str(caught.exception))
        self.assertIn(RESULT_OK, cd.DIAGNOSTIC_CODES)

    def test_refusal_is_a_value_error_with_a_derived_disposition(self):
        exc = cd.Refusal("lock_contention", "busy", cause="lock held",
                         remedy="retry", details={"cause_key": "lock_busy"})
        self.assertIsInstance(exc, ValueError)
        self.assertEqual(exc.code, "lock_contention")
        self.assertEqual(exc.message, "busy")
        self.assertEqual(exc.disposition, "retryable")
        payload = exc.envelope()
        self.assertEqual(payload["error"], "busy")
        self.assertEqual(payload["disposition"], "retryable")
        self.assertEqual(payload["details"], {"cause_key": "lock_busy"})

    def test_unknown_code_is_refused_at_construction(self):
        with self.assertRaises(ValueError):
            cd.refused("boom", code="not_a_real_code")
        with self.assertRaises(ValueError):
            cd.Refusal("not_a_real_code", "boom")

    def test_cause_key_never_enters_the_closed_code_table(self):
        payload = cd.refused("boom", cause_key="unit_ambiguous")
        self.assertEqual(payload["code"], "command_refused")
        self.assertNotIn("unit_ambiguous", cd.DIAGNOSTIC_CODES)

    def test_traceback_pin_is_opt_in(self):
        try:
            raise ValueError("inner defect")
        except ValueError as exc:
            plain = cd.refused_exc(exc)
        self.assertNotIn("traceback", plain["details"])
        old = os.environ.get("GOVERNANCE_CLI_TRACEBACK")
        os.environ["GOVERNANCE_CLI_TRACEBACK"] = "1"
        try:
            try:
                raise ValueError("inner defect")
            except ValueError as exc:
                pinned = cd.refused_exc(exc)
        finally:
            if old is None:
                os.environ.pop("GOVERNANCE_CLI_TRACEBACK", None)
            else:
                os.environ["GOVERNANCE_CLI_TRACEBACK"] = old
        self.assertIn("ValueError: inner defect", pinned["details"]["traceback"])

    def test_traceback_synthesis_failure_never_turns_a_refusal_into_an_error(self):
        """CR1-03: a failure while pinning an inline exception's source
        stack degrades to NO stack — the refusal still renders as one
        envelope (never a traceback)."""
        from unittest import mock
        old = os.environ.get("GOVERNANCE_CLI_TRACEBACK")
        os.environ["GOVERNANCE_CLI_TRACEBACK"] = "1"
        try:
            with mock.patch.object(cd.traceback, "extract_stack",
                                   side_effect=RuntimeError("no source")):
                payload = cd.refused_exc(ValueError("constructed inline"))
        finally:
            if old is None:
                os.environ.pop("GOVERNANCE_CLI_TRACEBACK", None)
            else:
                os.environ["GOVERNANCE_CLI_TRACEBACK"] = old
        self.assertNotIn("traceback", payload["details"])
        self.assertEqual(payload["code"], "command_refused")
        self.assertEqual(payload["cause"], "constructed inline")


class _MigrationDiagnosticSites(ast.NodeVisitor):
    """Resolve direct imports and simple local bindings in one source file."""

    def __init__(self):
        self.names = {"_fail": "_fail"}
        self.function = None
        self.catches_store_error = False
        self.helper_calls = []
        self.raise_sites = Counter()

    def _resolve(self, node):
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute) and self._resolve(node.value) == "governance_store":
            if node.attr == "StoreError":
                return "StoreError"
        if isinstance(node, ast.Call) and self._resolve(node.func) == "StoreError":
            return "StoreError instance"
        return None

    def visit_Import(self, node):
        for name in node.names:
            binding = name.asname or name.name.split(".")[0]
            self.names[binding] = "governance_store" if name.name == "governance_store" else None

    def visit_ImportFrom(self, node):
        for name in node.names:
            self.names[name.asname or name.name] = (
                "StoreError" if node.module == "governance_store" and name.name == "StoreError" else None
            )

    def visit_Assign(self, node):
        self.generic_visit(node)
        resolved = self._resolve(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.names[target.id] = resolved

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if isinstance(node.target, ast.Name) and node.value is not None:
            self.names[node.target.id] = self._resolve(node.value)

    def visit_FunctionDef(self, node):
        names, function, catches = self.names, self.function, self.catches_store_error
        self.names = names.copy()
        for arg in ast.walk(node.args):
            if isinstance(arg, ast.arg):
                self.names[arg.arg] = None
        self.function = node.name
        self.catches_store_error = False
        self.generic_visit(node)
        self.names, self.function, self.catches_store_error = names, function, catches

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ExceptHandler(self, node):
        names, catches = self.names, self.catches_store_error
        self.names = names.copy()
        self.catches_store_error = self._resolve(node.type) == "StoreError"
        if node.name:
            self.names[node.name] = "StoreError instance" if self.catches_store_error else None
        self.generic_visit(node)
        self.names, self.catches_store_error = names, catches

    def visit_Call(self, node):
        if self._resolve(node.func) == "_fail":
            self.helper_calls.append((node, self.function))
        self.generic_visit(node)

    def visit_Raise(self, node):
        if self._resolve(node.exc) in {"StoreError", "StoreError instance"} or (
            node.exc is None and self.catches_store_error
        ):
            self.raise_sites[self.function] += 1
        self.generic_visit(node)


class ClosedCodeTableTest(unittest.TestCase):
    """T5: every writer family's code/disposition table agrees with ours."""

    def test_segments_are_pairwise_disjoint(self):
        existing = set(cd.EXISTING_STRING_CODES)
        l0 = set(ERROR_CODE_DISPOSITIONS)
        new = set(cd.NEW_DIAGNOSTIC_CODES)
        self.assertEqual(existing & l0, set())
        self.assertEqual(existing & new, set())
        self.assertEqual(l0 & new, set())
        self.assertEqual(cd.DIAGNOSTIC_CODES, existing | l0 | new)
        s1a = {
            "command_refused", "unit_already_exists", "review_round_not_integer",
            "review_record_exists", "unknown_governance_id", "governance_root_unresolved",
            "control_character", "task_table_parse_error", "unknown_dependency",
        }
        fix664 = {
            "degraded_line_closed", "degraded_line_unverified",
            "record_only_unbound", "line_conflict", "line_unbound",
        }
        self.assertTrue(s1a <= new)
        self.assertTrue(fix664 <= new)
        self.assertEqual(new - s1a, {"internal_error"} | fix664)

    def test_every_code_has_a_known_disposition(self):
        # ``ok`` is the success result code (RESULT_OK), carried in the closed
        # table for the existing-code inventory, never a refusal.
        for code in cd.DIAGNOSTIC_CODES - {RESULT_OK}:
            disposition = cd.disposition_for(code)
            self.assertIn(disposition, ERROR_DISPOSITIONS, code)
        self.assertEqual(cd.disposition_for("lock_contention"), "retryable")
        self.assertEqual(cd.disposition_for("command_refused"), "validation")
        for code, disposition in (
                ("degraded_line_closed", "conflict"),
                ("degraded_line_unverified", "manual"),
                ("record_only_unbound", "validation"),
                ("line_conflict", "conflict"),
                ("line_unbound", "validation")):
            self.assertEqual(cd.disposition_for(code), disposition, code)

    def test_fix664_line_codes_use_the_review_record_exit_ladder(self):
        """Registered line refusals keep the review-record expected-refusal exit."""
        for code, disposition in (
                ("degraded_line_closed", "conflict"),
                ("degraded_line_unverified", "manual"),
                ("record_only_unbound", "validation"),
                ("line_conflict", "conflict"),
                ("line_unbound", "validation")):
            payload = cd.refused("line refusal", code=code, cause_key=code)
            self.assertEqual(payload["code"], code)
            self.assertEqual(payload["disposition"], disposition)
            self.assertEqual(payload["details"]["cause_key"], code)
            self.assertEqual(cd.exit_code_for("review-record", code), 2)

    def test_family_code_tables_are_registered_and_agree(self):
        """contracts + execution_isolation + goal_bridge: code and disposition."""
        import execution_isolation
        import goal_bridge
        for table in (dict(ERROR_CODE_DISPOSITIONS),
                      dict(execution_isolation.ERROR_DISPOSITIONS),
                      dict(goal_bridge.ERROR_DISPOSITIONS)):
            for code, disposition in table.items():
                self.assertIn(code, cd.DIAGNOSTIC_CODES, code)
                self.assertEqual(cd.disposition_for(code), disposition, code)
        # task_row_update's table stores EXIT CODES, not dispositions: the
        # mirror must equal it value-for-value (ADR1R1-07).
        from task_row_update import TASK_ROW_UPDATE_RESULT_CODES
        self.assertEqual(dict(cd.TASK_ROW_UPDATE_EXIT_CODES),
                         dict(TASK_ROW_UPDATE_RESULT_CODES))

    def test_every_code_literal_in_a_diagnostic_payload_is_registered(self):
        """Only error/result payloads count as diagnostic codes."""
        payload_keys = {"error", "result", "decision", "detail", "disposition"}
        unregistered = {}
        for path in sorted(_INFRA_DIR.rglob("*.py")):
            rel = path.relative_to(_INFRA_DIR).as_posix()
            if rel.startswith("tests/") or rel.startswith("fixtures/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                code_values = []
                if isinstance(node, ast.Dict):
                    keys = [key.value for key in node.keys
                            if isinstance(key, ast.Constant)
                            and isinstance(key.value, str)]
                    if "code" in keys and payload_keys & set(keys):
                        value = node.values[keys.index("code")]
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            code_values.append(value.value)
                elif isinstance(node, ast.Call):
                    name = ast.unparse(node.func)
                    if name.rsplit(".", 1)[-1] in ("refused", "envelope_fields"):
                        for keyword in node.keywords:
                            if (keyword.arg == "code"
                                    and isinstance(keyword.value, ast.Constant)
                                    and isinstance(keyword.value.value, str)):
                                code_values.append(keyword.value.value)
                    elif name == "Refusal" and node.args:
                        first = node.args[0]
                        if (isinstance(first, ast.Constant)
                                and isinstance(first.value, str)):
                            code_values.append(first.value)
                for code in code_values:
                    if code not in cd.DIAGNOSTIC_CODES:
                        unregistered.setdefault(rel, set()).add(code)
        self.assertEqual(unregistered, {})

    def test_closure_chain_literal_refusals_agree_with_the_table(self):
        source = (_INFRA_DIR / "closure_chain.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        cancel_def = next(node for node in ast.walk(tree)
                          if isinstance(node, ast.FunctionDef)
                          and node.name == "_cancel_refusal")
        seen = 0
        dynamic = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            pairs = {key.value: value for key, value in zip(node.keys, node.values)
                     if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            error = pairs.get("error")
            if not (isinstance(error, ast.Constant) and error.value is True):
                continue
            code = pairs.get("code")
            if not isinstance(code, ast.Constant):
                # The one dynamic code is ``_cancel_refusal``'s own literal
                # (§2.1 fact list); its call sites are scanned separately.
                self.assertTrue(
                    cancel_def.lineno <= node.lineno <= cancel_def.end_lineno,
                    "literal refusal with a dynamic code outside "
                    "_cancel_refusal at line {0}".format(node.lineno))
                dynamic += 1
                continue
            self.assertIn(code.value, cd.DIAGNOSTIC_CODES, node.lineno)
            disposition = pairs.get("disposition")
            if isinstance(disposition, ast.Constant):
                self.assertEqual(disposition.value,
                                 cd.disposition_for(code.value), node.lineno)
            seen += 1
        self.assertEqual(dynamic, 1)
        self.assertGreaterEqual(seen, 27)

    def test_cancel_refusal_call_sites_use_l0_codes(self):
        source = (_INFRA_DIR / "closure_chain.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        seen = 0
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_cancel_refusal"):
                continue
            code_arg = (node.args[1] if len(node.args) > 1
                        else next((kw.value for kw in node.keywords
                                   if kw.arg == "code"), None))
            self.assertIsInstance(code_arg, ast.Constant,
                                  "dynamic _cancel_refusal code at line {0}"
                                  .format(node.lineno))
            self.assertIn(code_arg.value, ERROR_CODE_DISPOSITIONS, node.lineno)
            seen += 1
        self.assertGreaterEqual(seen, 5)

    def test_decision_migration_fail_codes_and_store_error_sites(self):
        """T5: inventory literal refusal codes and count local StoreError raises.

        Count a second raise in the same function, calls via imported aliases,
        and non-call raises of a locally bound or caught StoreError. Count
        bare re-raises only in a handler for StoreError. Dynamic _fail payloads
        need explicit registration. Cross-module raises in governance_store
        (_refuse) and decision_repository (_fail) remain outside this scan.
        test_decision_migration.py exercises lock_contention end to end.
        """
        source = (_INFRA_DIR / "decision_migration.py").read_text(
            encoding="utf-8")
        self._assert_decision_migration_diagnostic_sites(source)

    def _assert_decision_migration_diagnostic_sites(self, source):
        sites = _MigrationDiagnosticSites()
        sites.visit(ast.parse(source))
        codes = set()
        dynamic = []
        for node, function in sites.helper_calls:
            argument = node.args[0] if node.args else None
            if not isinstance(argument, ast.Dict):
                dynamic.append((node.lineno, function))
                continue
            pairs = {key.value: value
                     for key, value in zip(argument.keys, argument.values)
                     if isinstance(key, ast.Constant)
                     and isinstance(key.value, str)}
            code = pairs.get("code")
            self.assertIsInstance(
                code, ast.Constant,
                "dynamic code in a _fail dict at line {0}".format(
                    node.lineno))
            codes.add(code.value)
        # Named allowances: none today.  Add a tuple here (with the reason)
        # if a dynamic _fail call ever appears.
        self.assertEqual(dynamic, [])
        self.assertEqual(codes, {
            "illegal_transition", "manual_intervention",
            "operation_id_conflict", "revision_conflict",
            "schema_violation"})
        for code in codes:
            self.assertIn(code, cd.DIAGNOSTIC_CODES, code)
            self.assertIn(cd.disposition_for(code), ERROR_DISPOSITIONS, code)

        self.assertEqual(sites.raise_sites, {"_fail": 1})

    def test_decision_migration_diagnostic_guard_rejects_unregistered_paths(self):
        source = (_INFRA_DIR / "decision_migration.py").read_text(encoding="utf-8")
        direct_raise = "    raise StoreError(payload)"
        mutations = (
            ("second raise in _fail", source.replace(direct_raise, f"{direct_raise}\n{direct_raise}", 1)),
            ("renamed helper with unknown code",
             source + '\nrenamed_fail = _fail\nrenamed_fail({"code": "unknown_code"})\n'),
            ("assigned instance of imported alias",
             source + "\nfrom governance_store import StoreError as Alias\n"
             "def extra_raise(payload):\n    err = Alias(payload)\n    raise err\n"),
            ("named re-raise", source + "\ndef extra_raise():\n"
             "    try:\n        work()\n    except StoreError as err:\n        raise err\n"),
            ("bare re-raise", source + "\ndef extra_raise():\n"
             "    try:\n        work()\n    except StoreError:\n        raise\n"),
        )
        for case, mutated_source in mutations:
            with self.subTest(case=case):
                self.assertNotEqual(mutated_source, source)
                with self.assertRaises(AssertionError):
                    self._assert_decision_migration_diagnostic_sites(mutated_source)

        unrelated_reraise = (
            "\ndef propagate_value_error():\n"
            "    try:\n        work()\n    except ValueError:\n        raise\n"
        )
        self._assert_decision_migration_diagnostic_sites(source + unrelated_reraise)
        aliased_source = source.replace("    StoreError,\n", "    StoreError as Alias,\n", 1)
        aliased_source = aliased_source.replace(direct_raise, "    raise Alias(payload)", 1)
        self.assertNotEqual(aliased_source, source)
        self._assert_decision_migration_diagnostic_sites(aliased_source)

    def test_emit_helper_is_gone(self):
        # §2.10: the unused unified writer is removed; S1b introduces the
        # single writer at the composition root.
        self.assertFalse(hasattr(cd, "emit"))
        self.assertNotIn("emit", cd.__all__)


class ExitLadderGoldenTableTest(unittest.TestCase):
    """Every family keeps the 0.102.0 values — frozen literal tables."""

    def test_task_row_update_family_matches_the_0_102_0_table(self):
        self.assertEqual(dict(cd.TASK_ROW_UPDATE_EXIT_CODES), GOLDEN_TASK_ROW_UPDATE)
        for code, expected in GOLDEN_TASK_ROW_UPDATE.items():
            self.assertEqual(cd.exit_code_for("task-row-update", code), expected, code)
        # Out-of-table codes land on their disposition class (§2.8);
        # an unregistered code has no disposition → source default 6.
        self.assertEqual(cd.exit_code_for("task-row-update", "command_refused"), 3)
        self.assertEqual(cd.exit_code_for("task-row-update", "unknown_dependency"), 3)
        self.assertEqual(cd.exit_code_for("task-row-update", "lock_contention"), 5)
        self.assertEqual(cd.exit_code_for("task-row-update", "manual_intervention"), 6)
        self.assertEqual(cd.exit_code_for("task-row-update", "mystery"), 6)

    def test_task_row_update_mirror_equals_its_source_table(self):
        from task_row_update import TASK_ROW_UPDATE_RESULT_CODES
        self.assertEqual(dict(cd.TASK_ROW_UPDATE_EXIT_CODES),
                         dict(TASK_ROW_UPDATE_RESULT_CODES))
        self.assertEqual(set(cd.TASK_ROW_UPDATE_EXIT_CODES),
                         set(GOLDEN_TASK_ROW_UPDATE))

    def test_governance_store_family_matches_the_0_102_0_table(self):
        for code, expected in GOLDEN_GOVERNANCE_STORE.items():
            self.assertEqual(cd.exit_code_for("evidence-append", code), expected, code)
        self.assertEqual(cd.exit_code_for("decision-append", "lock_contention"), 3)
        self.assertEqual(cd.exit_code_for("evidence-append", "loop_binding"), 2)
        # FIX-688 extends the closed L0 enum with seven bridge/adapter codes
        # beyond the frozen 0.102.0 governance-store table (design v9a §6).
        fix688_codes = {"path_switch_required", "goal_parked",
                        "tree_tail_pending", "goal_artifact_too_large",
                        "goal_round_limit_extension_cap",
                        "tree_budget_stop_failed",
                        "goal_recovery_api_unavailable"}
        self.assertEqual(set(GOLDEN_GOVERNANCE_STORE) | fix688_codes,
                         set(ERROR_CODE_DISPOSITIONS))
        for code in fix688_codes:
            self.assertNotIn(code, GOLDEN_GOVERNANCE_STORE)

    def test_governance_store_emit_returns_the_same_ladder(self):
        import governance_store as gs
        for code, expected in GOLDEN_GOVERNANCE_STORE.items():
            payload = {"error": True, "code": code,
                       "disposition": ERROR_CODE_DISPOSITIONS[code],
                       "detail": "x"}
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gs._emit(payload), expected, code)

    def test_emit_falls_back_to_the_original_payload(self):
        """CR0-13: an envelope the table cannot describe must not become a
        traceback — the refusal still prints and keeps the family exit."""
        import governance_store as gs
        payload = {"error": True, "code": "not_a_registered_code",
                   "disposition": "manual", "detail": "x"}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = gs._emit(payload)
        self.assertEqual(code, 2)
        printed = json.loads(buffer.getvalue())
        self.assertEqual(printed["code"], "not_a_registered_code")
        self.assertEqual(printed["error"], True)
        self.assertNotIn("cause", printed)

    def test_enforcement_check_matches_the_0_102_0_table(self):
        import enforcement as enf
        for decision, expected in GOLDEN_ENFORCEMENT.items():
            self.assertEqual(cd.exit_code_for("enforcement-check", decision),
                             expected, decision)
        self.assertEqual(cd.exit_code_for("enforcement-check", "mystery"),
                         enf.EXIT_HARD_BLOCK)
        self.assertEqual(
            {enf.DECISION_ALLOW: enf.EXIT_ALLOW,
             enf.DECISION_HARD_BLOCK: enf.EXIT_HARD_BLOCK,
             enf.DECISION_THROTTLE: enf.EXIT_THROTTLE,
             enf.DECISION_STALE_NOTICE: enf.EXIT_STALE_NOTICE},
            GOLDEN_ENFORCEMENT)

    def test_loop_family_is_always_two(self):
        for code, expected in GOLDEN_LOOP.items():
            self.assertEqual(cd.exit_code_for("loop", code), expected, code)

    def test_commands_outside_the_four_families_refuse_with_two(self):
        for command in ("change-triage", "review-record", "gate-check",
                        "check-governance", "verify", None):
            self.assertEqual(cd.exit_code_for(command, "command_refused"), 2)
        self.assertEqual(cd.exit_code_for("change-triage", RESULT_OK), 0)

    def test_alias_group_keys_share_one_family(self):
        """registry handler alias groups: every key of one handler maps to
        the same family, and every family key is a declared command key."""
        groups = registry.handler_alias_groups()
        self.assertTrue(groups, "expected at least one multi-key handler")
        for handler, keys in groups.items():
            self.assertEqual({cd.family_for(key) for key in keys},
                             {cd.family_for(keys[0])}, (handler, keys))
        declared = set(registry.command_keys())
        self.assertEqual(set(cd.COMMAND_FAMILIES) - declared, set())


class RendererTest(unittest.TestCase):
    def test_text_mode_is_the_documented_four_line_shape(self):
        stream = io.StringIO()
        cd.render_text(
            cd.refused("CODE-003：没有可绑定的开放工作单元（found 0）",
                       code="loop_binding",
                       cause="任务 CODE-003 的单元 CODEREV-003 状态为 completed；"
                             "当前没有 active/dormant 单元",
                       remedy="已完成单元的补记用 review-record --record-only；"
                              "复审请对当前活跃单元登记",
                       cause_key="unit_not_found"),
            program="verify_workflow", stream=stream)
        self.assertEqual(stream.getvalue().splitlines(), [
            "verify_workflow: error: loop_binding [unit_not_found] — "
            "CODE-003：没有可绑定的开放工作单元（found 0）",
            "  原因: 任务 CODE-003 的单元 CODEREV-003 状态为 completed；"
            "当前没有 active/dormant 单元",
            "  处理: 已完成单元的补记用 review-record --record-only；"
            "复审请对当前活跃单元登记",
        ])


class CompositionRootBoundaryTest(unittest.TestCase):
    """``main`` renders an escaped Refusal and lets every other error through."""

    def _main_with(self, handler, argv):
        from unittest import mock
        import registry as registry_module
        import workflow_cli
        with mock.patch.object(registry_module, "load_handler", return_value=handler):
            return workflow_cli.main(argv)

    def _run(self, handler, argv):
        stderr = io.StringIO()
        old = sys.stderr
        sys.stderr = stderr
        try:
            with self.assertRaises(SystemExit) as caught:
                self._main_with(handler, argv)
        finally:
            sys.stderr = old
        return caught.exception.code, stderr.getvalue()

    def test_escaped_refusal_is_rendered_with_the_family_value(self):
        import workflow_cli

        def handler(_args):
            raise cd.Refusal("lock_contention", "escaped refusal")

        old = workflow_cli._DISPATCH_COMMAND
        try:
            code, _stderr = self._run(handler, ["loop", "status"])
            self.assertEqual(code, 2)  # loop family: refusal → 2
            code, stderr = self._run(
                handler, ["task-row-update", "--task", "FIX-1"])
            self.assertEqual(code, 5)  # task_row_update: retryable → 5
        finally:
            workflow_cli._DISPATCH_COMMAND = old
        self.assertIn("verify_workflow: error: lock_contention — escaped refusal",
                      stderr)

    def test_other_exceptions_keep_the_traceback(self):
        def handler(_args):
            raise KeyError("unexpected")

        with self.assertRaises(KeyError):
            self._main_with(handler, ["verify"])

    def test_dispatch_command_is_the_parsed_command_not_an_argv_scan(self):
        import workflow_cli
        old = workflow_cli._DISPATCH_COMMAND
        try:
            self.assertEqual(workflow_cli._record_dispatch_command(None), None)
            self.assertIsNone(workflow_cli._dispatch_command())
            # A global option value that equals a command key must not matter:
            # only the parsed command is recorded.
            workflow_cli._record_dispatch_command("evidence-append")
            self.assertEqual(workflow_cli._dispatch_command(), "evidence-append")
            self.assertEqual(cd.exit_code_for(workflow_cli._dispatch_command(),
                                              "lock_contention"), 3)
        finally:
            workflow_cli._DISPATCH_COMMAND = old


class ExistingExitBehaviourTest(unittest.TestCase):
    """End-to-end: the documented S1a red→green points."""

    def test_loop_start_missing_acceptance_is_an_envelope_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["loop", "start", "--unit", "FEAT-001",
                             "--tier", "inner"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            payload = _envelope_from(proc.stdout)
            self.assertTrue(payload["remedy"])

    def test_loop_refusal_survives_a_non_utf8_stdio(self):
        """CR0-16: the Chinese remedy must not crash on a cp1252 pipe."""
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["loop", "start", "--unit", "FEAT-001",
                             "--tier", "inner"], cwd=tmp,
                            env_extra={"PYTHONIOENCODING": "cp1252"})
            self.assertEqual(proc.returncode, 2, proc.stderr)
            payload = _envelope_from(proc.stdout, proc.stderr)
            self.assertIn("按 `cause`", payload["remedy"])

    def test_loop_gate_unknown_unit_is_an_envelope_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["loop", "gate", "--unit", "NOPE",
                             "--gate", "G6", "--review", "NOPE"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            payload = _envelope_from(proc.stdout)
            self.assertIn("unknown work unit", payload["error"])

    def test_loop_gate_review_from_another_iteration_is_an_envelope(self):
        """Design §S1a point ③: the stale-binding refusal."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git_repo(root)
            start = _run_cli(
                ["loop", "start", "--unit", "FEAT-001", "--tier", "inner",
                 "--goal", "g", "--acceptance", "a",
                 "--check-command", '["echo", "hi"]', "--expect-output", "hi"],
                cwd=root)
            self.assertEqual(start.returncode, 0, start.stdout + start.stderr)
            (root / "report.md").write_text(
                "**审查结论**: **APPROVED**\n\nok\n", encoding="utf-8")
            record = _run_cli(
                ["review-record", "--task", "FEAT-001", "--round", "0",
                 "--result", "APPROVED", "--report", "report.md",
                 "--reviewer", "code-reviewer", "--unit", "FEAT-001",
                 "--gate", "G6"], cwd=root)
            self.assertEqual(record.returncode, 2, record.stdout + record.stderr)
            self.assertIn("requires its declared acceptance evidence",
                          json.loads(record.stdout)["error"])
            from unittest.mock import patch
            from authority_ledger import LedgerWriter
            import loop_workflow
            from review_record import write_review_record

            governance = root / ".governance"
            self.assertFalse(LedgerWriter(governance).state["reviews"])
            self.assertFalse((governance / "review-FEAT-001-R0.md").exists())
            self.assertFalse((governance / "evidence-log.md").exists())
            self.assertEqual(0, loop_workflow._payload(governance / "flow-unit-runtime.json")
                             ["flow_units"][0]["loop_state"]["cas_version"])

            # Register a real eligible review. Interrupt only its final gate call;
            # a second review then advances the same unit to its next iteration.
            self.assertEqual(_run_cli(["loop", "start", "--unit", "FEAT-002", "--tier", "inner",
                                       "--goal", "Review", "--acceptance", "Signed assessment"],
                                      cwd=root).returncode, 0)
            with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("after registration")):
                pending = write_review_record(root=root, task_id="FEAT-002", unit_id="FEAT-002", gate_id="G6",
                                              round_n=0, reviewer="code-reviewer", result="APPROVED",
                                              report_path="report.md")
            self.assertEqual(pending["code"], "loop_gate_pending")
            (root / "repair.md").write_text("Review found unfinished work.\n审查结论：NEEDS_CHANGE\n", encoding="utf-8")
            other = _run_cli(["review-record", "--task", "FEAT-002", "--round", "1", "--result", "NEEDS_CHANGE",
                              "--report", "repair.md", "--reviewer", "code-reviewer", "--unit", "FEAT-002",
                              "--gate", "G6"], cwd=root)
            self.assertEqual(other.returncode, 0, other.stdout + other.stderr)
            gate = _run_cli(
                ["loop", "gate", "--unit", "FEAT-002", "--gate", "G6",
                 "--review", "REVIEW-FEAT-002-R0"], cwd=root)
            self.assertEqual(gate.returncode, 2, gate.stderr)
            self.assertNotIn("Traceback", gate.stderr)
            payload = _envelope_from(gate.stdout, gate.stderr)
            self.assertEqual(payload["error"],
                             "review belongs to another gate or iteration")
            self.assertTrue(payload["remedy"])

    def test_review_record_refusal_is_an_envelope_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["review-record", "--task", "FEAT-999", "--round", "1",
                             "--result", "APPROVED", "--report", "nope.md"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            payload = _envelope_from(proc.stdout)
            self.assertTrue(payload["remedy"])

    def test_change_triage_refusal_is_an_envelope_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(
                ["change-triage", "--task", "FEAT-999", "--priority", "P0",
                 "--demand-source", "user-named", "--files", "x.py"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            _envelope_from(proc.stdout, proc.stderr)

    def test_change_triage_replay_with_different_scope_is_an_envelope(self):
        """Design §S1a point ④: the replay-scope refusal."""
        args = ["change-triage", "--task", "FIX-999", "--title", "t",
                "--acceptance", "a", "--priority", "P0",
                "--demand-source", "user-named", "--demand-basis", "quoted",
                "--reason", "r"]
        with tempfile.TemporaryDirectory() as tmp:
            first = _run_cli([*args, "--files", "x.py"], cwd=tmp)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            replay = _run_cli([*args, "--files", "y.py"], cwd=tmp)
            self.assertEqual(replay.returncode, 2, replay.stderr)
            self.assertNotIn("Traceback", replay.stderr)
            payload = _envelope_from(replay.stdout, replay.stderr)
            self.assertEqual(payload["error"],
                             "an immutable intake record already exists with "
                             "different scope")
            self.assertIn("change-triage", payload["remedy"])

    def test_structured_writer_refusal_keeps_error_true_and_gains_the_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(
                ["evidence-append", "--task", "FEAT-001", "--type", "t",
                 "--description", "d", "--basis", "b", "--artifacts", "a"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertIs(payload["error"], True)
            for key in ("code", "disposition", "cause", "remedy", "details"):
                self.assertIn(key, payload)

    def test_governance_store_retryable_exits_three(self):
        with tempfile.TemporaryDirectory() as tmp:
            governance = Path(tmp) / ".governance"
            lock_dir = governance / ".governance-store-locks"
            lock_dir.mkdir(parents=True)
            (governance / "evidence-log.md").write_text(
                "# 当前项目证据记录\n\n"
                "| id | task | type | description | basis | artifacts | actor "
                "| date | gate | conclusion |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n\n",
                encoding="utf-8")
            (lock_dir / "evidence-log.md.lock").write_text("held", encoding="utf-8")
            proc = _run_cli(
                ["evidence-append", "--project-root", tmp, "--task", "FIX-999",
                 "--type", "产品代码", "--description", "d", "--basis", "b",
                 "--artifacts", "a", "--timeout", "0.2",
                 "--operation-id", "op-0123456789abcdef0123456789abcdef"], cwd=tmp)
            self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            # The writer family keeps its boolean ``error`` flag (the
            # documented S1a variant) and gains the other envelope members.
            self.assertIs(payload["error"], True)
            for key in ("code", "disposition", "cause", "remedy", "details"):
                self.assertIn(key, payload)
            self.assertEqual(payload["code"], "lock_contention")
            self.assertEqual(payload["disposition"], "retryable")

    def test_task_row_update_family_exit_ladder_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plan-tracker.md").write_text(_plan_table(), encoding="utf-8")
            base = ["task-row-update", "--project-root", tmp,
                    "--file", "plan-tracker.md", "--task", "FIX-999",
                    "--reason", "r"]

            validation = _run_cli([*base, "--from", "dev", "--to", "review",
                                   "--refs", "nope"], cwd=root)
            self.assertEqual(validation.returncode, 3, validation.stdout)
            self.assertEqual(json.loads(validation.stdout)["result"]["code"],
                             "schema_violation")

            conflict = _run_cli([*base, "--from", "dev", "--to", "review",
                                 "--expected-revision", "999"], cwd=root)
            self.assertEqual(conflict.returncode, 4, conflict.stdout)
            self.assertEqual(json.loads(conflict.stdout)["result"]["code"],
                             "revision_conflict")

            manual = _run_cli([*base, "--file", ".", "--from", "dev",
                               "--to", "review"], cwd=root)
            self.assertEqual(manual.returncode, 6, manual.stdout)
            self.assertEqual(json.loads(manual.stdout)["result"]["code"],
                             "manual_intervention")

            holder = subprocess.Popen(
                [sys.executable, "-c",
                 "import sys, time\n"
                 "sys.path.insert(0, sys.argv[1])\n"
                 "from pathlib import Path\n"
                 "from task_row_update import _write_lock\n"
                 "with _write_lock(Path(sys.argv[2])):\n"
                 "    print('locked', flush=True)\n"
                 "    time.sleep(float(sys.argv[3]))\n",
                 str(_INFRA_DIR), str(root / "plan-tracker.md"), "8"],
                stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                contended = _run_cli([*base, "--from", "dev", "--to", "review"],
                                     cwd=root)
            finally:
                holder.kill()
                holder.wait()
            self.assertEqual(contended.returncode, 5, contended.stdout)
            self.assertEqual(json.loads(contended.stdout)["result"]["code"],
                             "lock_contention")

    def test_enforcement_check_exit_ladder_end_to_end(self):
        def facts(boundary="dispatch-execute", obligations=None, ages=None,
                  revision=1, limit=None, source=None):
            payload = {
                "boundary": boundary,
                "action": {"task_id": "T-1", "revision": revision,
                           "channel": "normal", "wip_checkpoint": False,
                           "actor": "dev-1"},
                "state": {
                    "expected_revision": {"T-1": 1},
                    "active_identities": [],
                    "authorized_writers": {"dev-1": ["skills/**"]},
                    "unresolved_reviews": [],
                    "review_obligations": obligations or [],
                    "surface_age_days": ages or {"gate": 0, "overview": 0,
                                                 "tpa": 0, "risk": 0},
                },
            }
            if limit is not None:
                payload["state"]["review_debt_budget_user_limit"] = limit
            if source is not None:
                payload["state"]["review_debt_budget_source"] = source
            return payload

        heavy = [{"id": "R2-T9", "severity": 5, "age_days": 25}]
        cases = [
            ("ALLOW", facts(), 0),
            # DEC-592: the default line 100 only discloses; over-line
            # admission still exits 0.
            ("ALLOW", facts(obligations=heavy), 0),
            ("HARD_BLOCK", facts(revision=9), 2),
            # A verified user limit at 50 (decision DEC-1) is the only
            # hard admission stop.
            ("THROTTLE", facts(obligations=heavy, limit=50,
                               source="DEC-1"), 3),
            ("STALE_NOTICE", facts(boundary="accept-completion",
                                   ages={"gate": 9, "overview": 2, "tpa": 1,
                                         "risk": 0}), 4),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp) / ".governance"
            gov.mkdir()
            (gov / "decision-log.md").write_text(
                "# 决策记录\n\n"
                "| DEC-1 | 2026-12-16 | 用户 | 用户上限 50 | 依据 |\n",
                encoding="utf-8")
            for index, (decision, payload, expected) in enumerate(cases):
                path = Path(tmp) / "facts-{0}.json".format(index)
                path.write_text(json.dumps(payload), encoding="utf-8")
                proc = _run_cli(["enforcement-check", "--facts", str(path),
                                 "--record-dir", tmp], cwd=tmp)
                self.assertEqual(proc.returncode, expected,
                                 (decision, proc.stdout, proc.stderr))
                parsed = json.loads(proc.stdout)
                self.assertEqual(parsed["decision"], decision)
                # Every judged decision carries the review_debt block
                # (DEC-592 caliber); the CLI fills the streak before
                # writing the log record.
                self.assertIsInstance(parsed["review_debt"], dict)
                self.assertIn("over_line_streak", parsed["review_debt"])
                if decision == "THROTTLE":
                    self.assertEqual(parsed["review_debt"]["limit_state"],
                                     "set")
                    self.assertEqual(parsed["review_debt"]["user_limit"], 50)
                    self.assertEqual(parsed["review_debt"]["source"],
                                     "DEC-1")
                if expected == 0 and payload["state"]["review_obligations"]:
                    self.assertTrue(parsed["review_debt"]["over"])
                    self.assertTrue(parsed["review_debt"]["disclosure"])

    def test_gate_check_required_arguments_use_the_text_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["gate-check", "G6"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout)
            self.assertEqual(proc.stdout, "")
            self.assertIn("gate-check: error: command_refused — gate-check "
                          "requires --unit and --review", proc.stderr)
            self.assertIn("处理:", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_gate_check_functional_refusal_uses_the_text_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["gate-check", "G6", "--unit", "NOPE",
                             "--review", "NOPE"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout)
            self.assertEqual(proc.stdout, "")
            self.assertIn("gate-check: error: command_refused — unknown work unit",
                          proc.stderr)
            self.assertIn("处理:", proc.stderr)

    def test_root_resolution_refusal_uses_the_text_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["--project-root"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout)
            self.assertEqual(proc.stdout, "")
            self.assertIn("verify_workflow: error: command_refused — "
                          "--project-root requires a path", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_unexpected_exception_still_tracebacks_with_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["check-governance"], cwd=tmp)
            self.assertEqual(proc.returncode, 1, proc.stdout[-2000:])
            self.assertIn("Traceback", proc.stderr)


class WriterFamilyEnvelopeTest(unittest.TestCase):
    """§2.1: the three writer modules' exits carry the variant envelope."""

    def test_execution_isolation_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = _run_cli(
                ["isolation-write", "--task", "FIX-1", "--files", "a.py",
                 "--action", "begin"], cwd=tmp)
            self.assertEqual(first.returncode, 0, first.stdout)
            second = _run_cli(
                ["isolation-write", "--task", "FIX-2", "--files", "a.py",
                 "--action", "begin"], cwd=tmp)
            self.assertEqual(second.returncode, 2, second.stdout)
            payload = json.loads(second.stdout)
            self.assertIs(payload["error"], True)
            self.assertEqual(payload["code"], "write_conflict")
            self.assertEqual(payload["disposition"], "conflict")
            self.assertIn("FIX-1", payload["cause"])
            self.assertIn("isolation-status", payload["remedy"])
            self.assertEqual(payload["details"], {})

    def test_execution_isolation_judge_verdict_has_no_error_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = _run_cli(
                ["isolation-write", "--task", "FIX-1", "--files", "a.py",
                 "--action", "begin"], cwd=tmp)
            self.assertEqual(first.returncode, 0, first.stdout)
            judged = _run_cli(
                ["isolation-write", "--task", "FIX-2", "--files", "a.py",
                 "--action", "judge"], cwd=tmp)
            self.assertEqual(judged.returncode, 2, judged.stdout)
            payload = json.loads(judged.stdout)
            self.assertIs(payload["allowed"], False)
            self.assertNotIn("error", payload)
            # The code comes from refusals[0]["reason"], the cause from
            # refusals[0]["detail"] (ADR1R1-04.1).
            self.assertEqual(payload["code"], "write_conflict")
            self.assertEqual(payload["disposition"], "conflict")
            self.assertIn("FIX-1", payload["cause"])
            self.assertIn("isolation-status", payload["remedy"])

    def test_goal_bridge_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["goal-bridge", "--action", "accept-delivery",
                             "--goal", "NOPE"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertIs(payload["error"], True)
            self.assertEqual(payload["code"], "schema_violation")
            self.assertEqual(payload["disposition"], "validation")
            self.assertTrue(payload["cause"])
            self.assertIn("goal-bridge --action status", payload["remedy"])
            self.assertEqual(payload["details"], {})

    def test_goal_bridge_judge_verdict_has_no_error_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_cli(["goal-bridge", "--action", "judge",
                             "--rounds", "999"], cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertIs(payload["any_danger"], True)
            self.assertNotIn("error", payload)
            self.assertNotIn("code", payload)

    def test_goal_bridge_accept_and_completion_verdicts(self):
        """The other two verdict faces (in-process: the verdict payloads need
        a bound goal / delivery state that the mock supplies)."""
        import argparse
        from unittest import mock
        import goal_bridge
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(action="accept-delivery", goal="G",
                                      text=False, clear_obligations=False)
            with mock.patch.object(
                    goal_bridge, "accept_bound_delivery",
                    return_value={"decision": "continue",
                                  "detail": "delivery not accepted yet"}):
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    code = goal_bridge.cmd_goal_bridge(args, governance_dir=tmp)
            payload = json.loads(buffer.getvalue())
            self.assertEqual(code, 2)
            self.assertNotIn("error", payload)
            self.assertEqual(payload["code"], "command_refused")
            self.assertEqual(payload["cause"], "delivery not accepted yet")
            self.assertIn("goal-bridge --action status", payload["remedy"])
            self.assertEqual(payload["decision"], "continue")

            args = argparse.Namespace(action="check-completion", goal="G",
                                      text=False, clear_obligations=False)
            with mock.patch.object(
                    goal_bridge, "_check_completion",
                    return_value={"pass": False, "state": "FAIL"}):
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    code = goal_bridge.cmd_goal_bridge(args, governance_dir=tmp)
            payload = json.loads(buffer.getvalue())
            self.assertEqual(code, 2)
            self.assertNotIn("error", payload)
            self.assertEqual(payload["code"], "command_refused")
            self.assertEqual(payload["cause"], cd.VERDICT_CAUSE)
            self.assertIs(payload["pass"], False)

    def test_closure_chain_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_script(
                _INFRA_DIR / "closure_chain.py",
                ["status", "--closure-id", "FIX-1"], cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertIs(payload["error"], True)
            self.assertEqual(payload["code"], "schema_violation")
            self.assertEqual(payload["disposition"], "validation")
            self.assertTrue(payload["cause"])
            self.assertEqual(payload["details"], {})
            # An unknown/malformed ID must not be answered with a lookup by
            # that same ID (design-addendum §2.1 T6 / R4 ADR1R3-03): the
            # validation disposition takes the input-correction line.
            self.assertNotIn("status --closure-id", payload["remedy"])
            self.assertEqual(payload["remedy"], cd.CLOSURE_VALIDATION_REMEDY)

    def test_closure_run_and_cancel_verdicts(self):
        """cmd_run halted → 2, cmd_cancel pending leg → 3, no error key.

        The exit code is computed from the ORIGINAL payload before the
        envelope helper runs (ADR1R1-04.3), so the added disposition never
        changes it.
        """
        import argparse
        import closure_chain as cc
        from unittest import mock
        closure_id = "closure-" + "0" * 32
        run_args = cc.build_parser().parse_args(["run", "--task", "FIX-1"])
        halted = {"closure_id": closure_id, "chain_id": "standard-ticket-closure",
                  "task": "FIX-1", "status": "blocked"}
        with mock.patch.object(cc, "run_chain", return_value=halted):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = cc.cmd_run(run_args)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 2)
        self.assertNotIn("error", payload)
        self.assertEqual(payload["code"], "command_refused")
        self.assertEqual(payload["disposition"], "validation")
        self.assertEqual(payload["cause"],
                         "closure chain stopped with status blocked")
        self.assertEqual(payload["remedy"], cd.COMMAND_REMEDIES["closure-chain"])

        cancel_args = cc.build_parser().parse_args(
            ["cancel", "--closure-id", closure_id,
             "--authorized-by", "Coordinator", "--reason", "stop"])
        pending = {"closure_id": closure_id, "status": "cancelled",
                   "reconciliation": {"consistent": False}}
        with mock.patch.object(cc, "cancel_closure", return_value=pending):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = cc.cmd_cancel(cancel_args)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 3)
        self.assertNotIn("error", payload)
        self.assertEqual(payload["code"], "command_refused")
        self.assertIn("convergence leg", payload["cause"])
        self.assertEqual(payload["remedy"], cd.COMMAND_REMEDIES["closure-chain"])

    def test_unregistered_code_falls_back_to_the_original_output(self):
        """§2.1 rule 2 / §2.9: an envelope the table cannot describe prints
        the payload unchanged (the static T5 guard keeps it unreachable)."""
        import execution_isolation
        payload = {"error": True, "code": "not_a_registered_code",
                   "disposition": "manual", "detail": "x"}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = execution_isolation._emit(payload)
        self.assertEqual(code, 2)
        printed = json.loads(buffer.getvalue())
        self.assertEqual(printed["code"], "not_a_registered_code")
        self.assertNotIn("cause", printed)


class TextExitTracebackTest(unittest.TestCase):
    """§2.5: the text exits show the pinned stack only with the switch."""

    def test_root_resolution_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            off = _run_cli(["--project-root"], cwd=tmp)
            on = _run_cli(["--project-root"], cwd=tmp,
                          env_extra={"GOVERNANCE_CLI_TRACEBACK": "1"})
            self.assertEqual(off.returncode, 2)
            self.assertNotIn("Traceback (most recent call last):", off.stderr)
            self.assertEqual(on.returncode, 2)
            self.assertIn("Traceback (most recent call last):", on.stderr)

    def test_gate_check_required_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            off = _run_cli(["gate-check", "G6"], cwd=tmp)
            on = _run_cli(["gate-check", "G6"], cwd=tmp,
                          env_extra={"GOVERNANCE_CLI_TRACEBACK": "1"})
            self.assertEqual(off.returncode, 2)
            self.assertNotIn("Traceback (most recent call last):", off.stderr)
            self.assertEqual(on.returncode, 2)
            self.assertIn("Traceback (most recent call last):", on.stderr)
            self.assertIn("gate-check: error: command_refused", on.stderr)
            # CR1-06: the required-argument guard passes the family remedy
            # explicitly (addendum §2.7), not the generic sentence.
            self.assertIn(cd.COMMAND_REMEDIES["gate-check"], off.stderr)
            self.assertIn(cd.COMMAND_REMEDIES["gate-check"], on.stderr)

    def test_composition_root_boundary(self):
        import registry as registry_module
        import workflow_cli
        from unittest import mock

        def handler(_args):
            raise cd.Refusal("lock_contention", "escaped refusal")

        for value, pinned in ((None, False), ("1", True)):
            stderr = io.StringIO()
            old_stderr = sys.stderr
            old_env = os.environ.pop("GOVERNANCE_CLI_TRACEBACK", None)
            if value is not None:
                os.environ["GOVERNANCE_CLI_TRACEBACK"] = value
            sys.stderr = stderr
            try:
                with mock.patch.object(registry_module, "load_handler",
                                       return_value=handler):
                    with self.assertRaises(SystemExit) as caught:
                        workflow_cli.main(["loop", "status"])
            finally:
                sys.stderr = old_stderr
                os.environ.pop("GOVERNANCE_CLI_TRACEBACK", None)
                if old_env is not None:
                    os.environ["GOVERNANCE_CLI_TRACEBACK"] = old_env
            text = stderr.getvalue()
            self.assertEqual(caught.exception.code, 2, text)
            self.assertIn("verify_workflow: error: lock_contention", text)
            self.assertEqual(
                "Traceback (most recent call last):" in text, pinned, text)
            self.assertIn("escaped refusal", text)


# Python 3.11 includes empty AST fields. Keep that shape where ast.dump
# offers a switch because newer versions omit some empty fields by default.
_AST_DUMP_OPTIONS = (
    {"show_empty": True} if "show_empty" in inspect.signature(ast.dump).parameters else {}
)


class RendererBypassGuardTest(unittest.TestCase):
    """AST guard: no hand-built refusal payload beside the renderer.

    Scan scope (design-addendum §2.4): every source file except
    ``cli_diagnostics`` and the tests, for the five forms that carry an
    ``error`` key — dict literals, ``dict(error=…)``, subscript assignment
    ``X["error"] = …``, ``setdefault("error", …)`` and an ``error`` in
    ``.update(…)`` (dict literal or keyword).

    Verdict (ADR1R1-01): a dict literal / ``dict(error=…)`` is a hit when
    its ``error`` value is not the constant ``False``/``None`` and the same
    dict has no constant ``code`` key; every subscript assignment,
    ``setdefault`` and ``update``-carried ``error`` is a hit (static code
    cannot see whether the mutated dict has a ``code``).  The hit set must
    EQUAL the registration set (all exemptions plus one deferred item), and
    every entry carries its file, enclosing function, the hit's ordinal
    inside that function (identical digests in one function are separate
    entries), the ``ast.dump`` digest of the ``error`` value, and a reason
    from exactly three admissible kinds.

    Blind area (ADR1R1-01): an ``error`` carried in through ``**`` is
    invisible — ``governance_store.py:345`` (``data.update(extra)``),
    ``:360`` and ``:372`` (``_result_dict(..., **extra)``); that dict gets
    its ``code`` at ``:339``.  Also invisible: ``update`` of a non-literal
    mapping and keys assembled from variables.

    Key limits (CR1-04): the function name in a key is the OUTERMOST
    enclosing function (``_returns_payload``'s ``wrapper`` is recorded
    under ``_returns_payload``).  Two weaknesses follow from that
    construction: (a) two hits inside the same outermost function whose
    ``error`` value expressions have the same digest can swap without
    changing the key set; (b) methods are keyed by bare method name, so two
    classes in one file that share a method name share the ordinal count.
    Both are declared here; the key composition itself is frozen by the
    registration equality.
    """

    #: The registered exemptions (design-addendum §2.4 table, as amended by
    #: ADR1R1-01/02, the Architect's R2 classification of the nine first-run
    #: out-of-list hits, and the Architect's classification of the FEAT-154 D8
    #: out-of-list hits).  Reasons use one of the three kinds.
    EXEMPT_SITES = {
        ("write_guard_state.py", "consume_violations", 1, "ccadad73636cf968"):
            "进程内返回值且不到任何 CLI 出口（reconcile_violation_state 转成 issue）",
        ("loop_paro_engine.py", "_append_with_receipt", 1, "5d8118c688586e21"):
            "不是拒绝的载荷形状（逐笔事件回执的原始异常，与 event_type、event_id、status 一起置于统一拒绝信封的 details.events 中）",
        ("loop_workflow.py", "verify_command", 1, "840e42a4bdef8052"):
            "不是拒绝的载荷形状（读它的键：command、error、output、expected_output）",
        ("loop_workflow.py", "verify_command", 2, "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（读它的键：command、error、output、expected_output）",
        ("web_console.py", "_web_console_probe", 1, "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（读它的键：state、error）",
        ("dsh_doctor.py", "_boundary_stage", 1, "5f6b429477da60e8"):
            "不是拒绝的载荷形状（读它的键：verdict、criteria、issues）",
        ("dsh_compat.py", "_composition_entry", 1, "d13ce664e46a3cb7"):
            "不是拒绝的载荷形状（透传上游面，键为 path、status、error）",
        ("closure_chain.py", "_read_locks_world", 1, "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（读它的键：readable、held_files、"
            "active_task_entry、other_lock_count）——agent-locks.json 读取"
            "结果里的事实，出口助手只补顶层，补不到它",
        ("governance_store.py", "_returns_payload", 1, "fc49e3ff31db631b"):
            "信封由出口助手 _emit 补（写入器族）",
        ("archguard_ratchet.py", "scan_reverse_dependencies", 1,
         "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（检查报告面：读它的键 count、lines、error；"
            "两个调用方都只取 count、lines）",
        ("authority_ledger.py", "status", 1, "5caa32673431d09c"):
            "不是拒绝的载荷形状（读取结果里的事实：读它的键 exists、"
            "event_count、last_seq、stale、error；挂在返回值的 snapshot "
            "下，status 动作退 0）",
        ("exploration_evidence.py", "check_exploration_channels", 1,
         "fc49e3ff31db631b"):
            "不是拒绝的载荷形状（检查报告面：读它的键 manifest、"
            "dated_anchor_required、error、native_anchored；挂在返回值的 "
            "adapters 下，拒绝判定在 issues）",
        ("exploration_evidence.py", "check_exploration_channels", 2,
         "fc49e3ff31db631b"):
            "不是拒绝的载荷形状（检查报告面：读它的键 manifest、"
            "dated_anchor_required、error、native_anchored；挂在返回值的 "
            "adapters 下，拒绝判定在 issues）",
        ("exploration_evidence.py", "check_exploration_channels", 3,
         "fc49e3ff31db631b"):
            "不是拒绝的载荷形状（检查报告面：读它的键 manifest、"
            "dated_anchor_required、error、native_anchored；挂在返回值的 "
            "adapters 下，拒绝判定在 issues）",
        ("decision_migration.py", "_run", 1, "fc49e3ff31db631b"):
            "信封由出口助手 _emit 补（写入器族变体）",
        # FIX-690 K1 (design §1.2 step 7 / §2.2, N-33): the goal-bridge
        # line hooks return DISCLOSURE payloads whose design-mandated key
        # is ``error`` (no ``error: true``, no code).  The review
        # registration still exits 0; a refusal is raised separately by
        # review-record's line_parked guard (a registered code).
        ("goal_bridge.py", "note_review_accepted", 1, "75ab7163ad61e53e"):
            "不是拒绝的载荷形状（FIX-690 桥钩子披露面：读它的键 result、"
            "error；登记照常成功，拒绝判定在 review-record 的 guard）",
        ("goal_bridge.py", "note_review_accepted", 2, "b59cc227c6c74ab1"):
            "不是拒绝的载荷形状（FIX-690 桥钩子披露面：工件不可读的披露）",
        ("goal_bridge.py", "note_review_accepted", 3, "01384cb398c9facc"):
            "不是拒绝的载荷形状（FIX-690 桥钩子披露面：读取失败的披露）",
        ("goal_bridge.py", "note_review_accepted", 4, "5caa32673431d09c"):
            "不是拒绝的载荷形状（FIX-690 桥钩子披露面：异常转为披露）",
        ("goal_bridge.py", "note_review_segment_limit", 1,
         "75ab7163ad61e53e"):
            "不是拒绝的载荷形状（FIX-690 到限钩子披露面：读它的键 result、"
            "error；登记照常成功，拒绝判定在 review-record 的 guard）",
        ("goal_bridge.py", "note_review_segment_limit", 2,
         "b59cc227c6c74ab1"):
            "不是拒绝的载荷形状（FIX-690 到限钩子披露面：工件不可读的披露）",
        ("goal_bridge.py", "note_review_segment_limit", 3,
         "01384cb398c9facc"):
            "不是拒绝的载荷形状（FIX-690 到限钩子披露面：读取失败的披露）",
        ("goal_bridge.py", "note_review_segment_limit", 4,
         "5caa32673431d09c"):
            "不是拒绝的载荷形状（FIX-690 到限钩子披露面：异常转为披露）",
        ("goal_bridge.py", "_scan_task_artifacts", 1, "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（FIX-690 扫描的不可读工件清单：键 path、"
            "error；guard 另行 fail-closed 拒绝）",
        ("goal_bridge.py", "_scan_task_artifacts", 2, "94886227d37bba54"):
            "不是拒绝的载荷形状（FIX-690 扫描的不可读工件清单：键 path、"
            "error；guard 另行 fail-closed 拒绝）",
        ("review_record.py", "_review_bridge_hooks", 1,
         "5caa32673431d09c"):
            "不是拒绝的载荷形状（FIX-690 通过/到限钩子的异常披露；登记"
            "照常成功，拒绝判定在 line_parked guard）",
        ("review_record.py", "_task_line_parked_row", 1,
         "aa3f5c601fe3a047"):
            "不是拒绝的载荷形状（FIX-690 任务级线的证据账本读取失败标记；"
            "guard 另行 fail-closed 拒绝）",
        # FEAT-155 / D13 (handoff-export, 0.105.0): disclosure faces of the
        # read-only export/verify command; refusal decisions ride status and
        # exit codes, not the presence of an ``error`` key.
        ("handoff_export.py", "_load_authority_events", 1,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（读取结果披露面：结果含键 state、events、"
            "integrity、error（调用方读 state/integrity/skipped_lines）；"
            "读取失败只降级 state=unavailable，拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_load_authority_events", 2,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（读取结果披露面：结果含键 state、events、"
            "integrity、error（调用方读 state/integrity/skipped_lines）；"
            "读取失败只降级 state=unavailable，拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_pending_questions", 1,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（pending-questions 读取披露面：读它的键 "
            "state、items、error；解析失败只降级 state=parse_error/"
            "unavailable，拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_pending_questions", 2,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（pending-questions 读取披露面：读它的键 "
            "state、items、error；解析失败只降级 state=parse_error/"
            "unavailable，拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_pending_questions", 3,
         "79ad1971f1833147"):
            "不是拒绝的载荷形状（pending-questions 读取披露面：读它的键 "
            "state、items、error；结构校验失败只降级 state=parse_error，"
            "拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_pending_questions", 4,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（pending-questions 读取披露面：读它的键 "
            "state、items、error；状态集读取失败只降级 state=unavailable，"
            "拒绝判定在导出 status/退出码）",
        ("handoff_export.py", "_run_verify", 1, "c5eeac5274313420"):
            "不是拒绝的载荷形状（--verify 校验报告面：键 schema、status、"
            "reason、error、checksum_manifest、counts、mismatches、missing、"
            "objects；拒绝判定在 status 与退出码 2）",
        ("handoff_export.py", "cmd_handoff_export", 1,
         "c5eeac5274313420"):
            "不是拒绝的载荷形状（--output 写失败回执面：键 schema、status、"
            "error；拒绝判定在 status 与退出码 1）",
        # FEAT-154 / D8 (0.105.0): closeout cleanup read/plan/receipt result
        # surfaces; refusal decisions ride status, exit codes and findings,
        # not the presence of an ``error`` key.
        ("checks/closeout_domain.py", "_versioned_entries", 1,
         "d4d89d2b9a7360ee"):
            "不是拒绝的载荷形状（收尾清单/回执读取结果条目：读它的键 path、"
            "data、error、version、kind；读取失败记在条目里，拒绝判定在调用方 "
            "findings/status）",
        ("closeout_cleanup.py", "registered_temp_matches", 1,
         "d4d89d2b9a7360ee"):
            "不是拒绝的载荷形状（登记临时路径发现结果条目：读它的键 path、"
            "reason、error、cleanup_eligible；路径被拒只作发现事实，拒绝判定在"
            "调用方 findings/status）",
        ("closeout_cleanup.py", "_list_branch_refs", 1,
         "15f5c96ca6f9726e"):
            "不是拒绝的载荷形状（分支清单读取结果面：读它的键 available、"
            "error、local、remote；git 读取失败只降级 available=false，拒绝"
            "判定在调用方 findings/status）",
        ("closeout_cleanup.py", "apply_branch_deletes", 1,
         "15f5c96ca6f9726e"):
            "不是拒绝的载荷形状（分支删除错误条目：读它的键 ref、error；删除"
            "失败收集进 errors 列表，拒绝判定在 status 与退出码）",
        ("closeout_cleanup.py", "_work_directory_entries", 1,
         "d4d89d2b9a7360ee"):
            "不是拒绝的载荷形状（工作目录读取结果条目：读它的键 path、exists、"
            "action、error；路径无效只记 action=invalid_path，拒绝判定在调用方 "
            "plan status/errors）",
        ("closeout_cleanup.py", "apply_plan", 1, "fb18f0c759882011"):
            "不是拒绝的载荷形状（apply 计划校验错误条目：读它的键 path、error；"
            "路径校验失败收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 2, "f63c60a84b25f571"):
            "不是拒绝的载荷形状（apply 计划校验错误条目：读它的键 path、error；"
            "路径解析失败收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 3, "8c1caeaa592c43dc"):
            "不是拒绝的载荷形状（apply 计划校验错误条目：读它的键 path、error；"
            "硬排除路径被拒收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 4, "af8753304c6f5cbc"):
            "不是拒绝的载荷形状（apply 计划校验错误条目：读它的键 path、error；"
            "符号链接/reparse 被拒收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 5, "a8403d3e45c90475"):
            "不是拒绝的载荷形状（apply 计划校验错误条目：读它的键 path、error；"
            "git 跟踪状态不明被拒收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 6, "fb18f0c759882011"):
            "不是拒绝的载荷形状（apply 目录计划校验错误条目：读它的键 path、error；"
            "路径校验失败收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 7, "f63c60a84b25f571"):
            "不是拒绝的载荷形状（apply 目录计划校验错误条目：读它的键 path、error；"
            "路径解析失败收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 8, "204ee560a9f907f1"):
            "不是拒绝的载荷形状（apply 目录计划校验错误条目：读它的键 path、error；"
            "硬排除目录被拒收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 9, "af8753304c6f5cbc"):
            "不是拒绝的载荷形状（apply 目录计划校验错误条目：读它的键 path、error；"
            "符号链接/reparse 被拒收集进 plan_errors，拒绝判定在 status=refused 与退出码 2）",
        ("closeout_cleanup.py", "apply_plan", 10, "c5eeac5274313420"):
            "不是拒绝的载荷形状（apply 文件删除错误条目：读它的键 path、error；"
            "删除失败收集进 errors 列表，拒绝判定在 status 与退出码）",
        ("closeout_cleanup.py", "apply_plan", 11, "c5eeac5274313420"):
            "不是拒绝的载荷形状（apply 目录删除错误条目：读它的键 path、error；"
            "删除失败收集进 errors 列表，拒绝判定在 status 与退出码）",
        ("closeout_cleanup.py", "apply_plan", 12, "c5eeac5274313420"):
            "不是拒绝的载荷形状（apply 回执写入错误条目：读它的键 path、error；"
            "写入失败收集进 errors 列表并附带 receipt，拒绝判定在 status 与退出码）",
    }

    #: The one deferred item (§2.4 decision 3): a different command family's
    #: refusal face, closed no later than S1b's start.
    DEFERRED_SITES = {
        ("write_guard_state.py", "_management_refusal", 1, "d4d89d2b9a7360ee"):
            "延期项（§2.4 决定 3）：governance-write-guard 管理模式的拒绝面，"
            "接入信封不晚于 S1b 开工",
    }

    @staticmethod
    def _digest(node):
        serialized = ast.dump(
            node, annotate_fields=True, include_attributes=False, **_AST_DUMP_OPTIONS,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _enclosing_functions(tree):
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        enclosing = {}
        for node in ast.walk(tree):
            current, name = node, None
            while current in parents:
                current = parents[current]
                if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = current.name
            enclosing[node] = name
        return enclosing

    def _hits(self):
        raw = []
        for path in sorted(_INFRA_DIR.rglob("*.py")):
            rel = path.relative_to(_INFRA_DIR).as_posix()
            if rel.startswith("tests/") or rel.startswith("fixtures/"):
                continue
            if rel == "cli_diagnostics.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            enclosing = self._enclosing_functions(tree)
            for node in ast.walk(tree):
                found = []
                if isinstance(node, ast.Dict):
                    keys = [key.value if isinstance(key, ast.Constant)
                            and isinstance(key.value, str) else None
                            for key in node.keys]
                    if "error" in keys:
                        value = node.values[keys.index("error")]
                        falsey = (isinstance(value, ast.Constant)
                                  and value.value in (False, None))
                        if not falsey and "code" not in keys:
                            found.append(value)
                elif (isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Name)
                      and node.func.id == "dict"):
                    kwargs = {kw.arg: kw.value for kw in node.keywords}
                    if "error" in kwargs:
                        falsey = (isinstance(kwargs["error"], ast.Constant)
                                  and kwargs["error"].value in (False, None))
                        if not falsey and "code" not in kwargs:
                            found.append(kwargs["error"])
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (isinstance(target, ast.Subscript)
                                and isinstance(target.slice, ast.Constant)
                                and target.slice.value == "error"):
                            found.append(node.value)
                elif (isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "setdefault"
                      and node.args
                      and isinstance(node.args[0], ast.Constant)
                      and node.args[0].value == "error"):
                    found.append(node.args[1] if len(node.args) > 1 else node)
                elif (isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "update"):
                    for arg in list(node.args) + [kw.value for kw in node.keywords]:
                        if isinstance(arg, ast.Dict):
                            keys = [key.value if isinstance(key, ast.Constant)
                                    and isinstance(key.value, str) else None
                                    for key in arg.keys]
                            if "error" in keys:
                                value = arg.values[keys.index("error")]
                                falsey = (isinstance(value, ast.Constant)
                                          and value.value in (False, None))
                                if not falsey and "code" not in keys:
                                    found.append(value)
                    for kw in node.keywords:
                        if kw.arg == "error":
                            found.append(kw.value)
                for value in found:
                    raw.append((rel, enclosing[node], node.lineno, self._digest(value)))
        # The hit's ordinal inside its enclosing function.
        ordinal = {}
        sites = {}
        for rel, function, lineno, digest in sorted(raw, key=lambda item: item[2]):
            key = (rel, function)
            ordinal[key] = ordinal.get(key, 0) + 1
            sites[(rel, function, ordinal[key], digest)] = lineno
        return sites

    def test_hit_sites_equal_the_registration_set(self):
        sites = self._hits()
        expected = set(self.EXEMPT_SITES) | set(self.DEFERRED_SITES)
        extra = sorted(set(sites) - expected)
        missing = sorted(expected - set(sites))
        self.assertEqual(
            (extra, missing), ([], []),
            "out-of-list hits (report to the Architect, never self-exempt): "
            "{0}; registered sites no longer found: {1}".format(
                [(key, sites[key]) for key in extra], missing))
        for key, reason in list(self.EXEMPT_SITES.items()) + list(
                self.DEFERRED_SITES.items()):
            self.assertTrue(reason.strip(), key)

    def test_refusal_class_has_exactly_one_definition(self):
        definitions = []
        for path in sorted(_INFRA_DIR.rglob("*.py")):
            rel = path.relative_to(_INFRA_DIR).as_posix()
            if rel.startswith("tests/") or rel.startswith("fixtures/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name == "Refusal":
                    definitions.append(rel)
        self.assertEqual(definitions, ["cli_diagnostics.py"])


if __name__ == "__main__":
    unittest.main()
