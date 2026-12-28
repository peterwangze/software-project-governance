"""REL-108 S6 — object-location diagnostics for ``review_binding``.

Contract (design-0.102.1 §S6 + Architect ruling r0 §A1–A3 + design review r0
DR6-01–DR6-03, order v3): the
review-record binding no longer says only "expected one matching open work
unit, found N" and silently filters the units. The refusal keeps ``code``
``loop_binding`` and carries ``cause``/``remedy``/``details`` (the FEAT-134
envelope), with ``details.cause_key`` chosen by this priority:

  1. task, unit and gate match but the gate is outside the reviewer's
     signable gates -> ``reviewer_gate_not_allowed`` (the remedy names the
     registry roles with quotes, or ``--record-only`` with its consequence);
  2. ``--task`` names a work unit whose ``task_id`` is not ``PREFIX-NNN``
     (FIX-717 design v2 §4.4 third input; a unit whose ``task_id`` is
     ``PREFIX-NNN`` is an alias and binds to that task) -> ``unit_not_found``
     (point at its task);
  3. the task's units are all ended or blocked -> ``unit_not_found``
     (completed -> ``--record-only``, blocked -> ``loop resume --unit``);
  4. the task has no unit -> ``unit_not_found`` (``loop start``, or
     ``--record-only``);
  5. several open units -> ``unit_ambiguous`` (add ``--unit``, list them);
  6. the named ``--unit``/``--gate`` scope excludes every open unit,
     including a unit open at another gate -> ``unit_scope_mismatch`` (name
     the excluding sentence(s) and their remedies).

Every cause also reports ``details.candidates``. Real subprocesses against
temp governance directories; unit faces are rewritten to validator-valid
terminal states, not to whatever shape makes the code path run.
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

import loop_workflow  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"

TASK = "FIX-560"
UNIT = "rel108.s6.unit"
SECOND_UNIT = "rel108.s6.unit.two"
CODE_REVIEWER = "Code Reviewer Noether"
TEST_REVIEWER = "Test Reviewer Reed"
EVIDENCE_REF = "EVD-REL108-S6"
CANDIDATE_KEYS = {"unit", "status", "gate"}


def _run_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GOVERNANCE_CLI_TRACEBACK", None)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120,
    )


class _ObjectDiagnosticsFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".governance").mkdir()
        self.report = self.root / "review-report.md"
        self.report.write_text(
            "# report\n**审查结论**: **APPROVED**\n", encoding="utf-8")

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

    @property
    def gov(self):
        return self.root / ".governance"

    @property
    def record(self):
        return self.gov / "review-{0}-R0.md".format(TASK)

    def start_unit(self, unit_id=UNIT, task=TASK, tier="inner", gate=None):
        loop_workflow.start(
            self.root, unit_id=unit_id, task=task, tier=tier, gate=gate,
            goal="Name the object that failed to bind",
            acceptance="Every cause is named with its remedy")

    def set_terminal_status(self, unit_id, status):
        """Rewrite one unit to a validator-valid completed/blocked/withdrawn state."""
        runtime = self.gov / "flow-unit-runtime.json"
        state = json.loads(runtime.read_text(encoding="utf-8"))
        result, decision, gate_status, active = {
            "completed": ("APPROVED", "exit", "passed", False),
            "blocked": ("BLOCKED", "escalate", "blocked", True),
            "withdrawn": (None, None, "withdrawn", True),
        }[status]
        for unit in state["flow_units"]:
            if unit["flow_unit_id"] != unit_id:
                continue
            unit["runtime_status"] = status
            unit["loop_state"]["active_loop"] = active
            unit["gate_state"].update(
                status=gate_status, last_result=result,
                evidence_refs=[EVIDENCE_REF] if result else [])
            unit["loop_state"]["last_gate_result"] = result
            unit["gate_history"] = [] if result is None else [{
                "gate": unit["gate_state"]["gate_id"],
                "tier": unit["entry_tier"],
                "iteration": 0,
                "result": result,
                "evidence_ref": EVIDENCE_REF,
                "actor": "executor",
                "cas_version": unit["loop_state"]["cas_version"],
                "decision": decision,
            }]
            runtime.write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            return unit["gate_state"]["gate_id"]
        self.fail("unit {0} missing from the runtime".format(unit_id))

    def resume_command(self, unit_id, evidence="resolution.md", actor="executor"):
        return _run_cli([
            "loop", "resume", "--unit", unit_id, "--evidence", evidence,
            "--actor", actor, "--project-root", str(self.root),
        ], self.root)

    def review_record(self, *extra, task=TASK, reviewer=CODE_REVIEWER):
        return _run_cli([
            "review-record", "--project-root", str(self.root),
            "--task", task, "--round", "0", "--result", "APPROVED",
            "--report", str(self.report), "--reviewer", reviewer,
            *extra,
        ], self.root)

    def assert_diagnostic(self, completed, cause_key, requested_task=TASK):
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertNotIn("usage:", completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload.get("code"), "loop_binding", payload)
        self.assertEqual(payload.get("disposition"), "validation", payload)
        details = payload.get("details") or {}
        self.assertEqual(details.get("cause_key"), cause_key, payload)
        self.assertEqual(details.get("task"), requested_task, payload)
        self.assertTrue(payload.get("cause"), payload)
        self.assertTrue(payload.get("remedy"), payload)
        self.assertIn("candidates", details, payload)
        self.assertFalse(self.record.exists(),
                         "the refused request still wrote a review record")
        return payload, details

    def assert_candidates(self, details, expected):
        candidates = details.get("candidates")
        self.assertIsInstance(candidates, list, details)
        seen = [(entry.get("unit"), entry.get("status"), entry.get("gate"))
                for entry in candidates]
        self.assertEqual(sorted(seen), sorted(expected), details)
        for entry in candidates:
            self.assertEqual(set(entry), CANDIDATE_KEYS, entry)


class ReviewerGateDiagnosticTests(_ObjectDiagnosticsFixture):
    def test_gate_outside_reviewer_scope_names_the_signable_roles(self):
        self.start_unit()
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G6",
                               reviewer=TEST_REVIEWER),
            "reviewer_gate_not_allowed")
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        self.assertEqual(details.get("signable_roles"), ["code reviewer"], details)
        remedy = payload["remedy"]
        for role in details.get("signable_roles") or []:
            self.assertIn('"{0}"'.format(role), remedy)
        self.assertIn("must be signed by a registry role", remedy)
        self.assertIn("re-run with --reviewer set to the role that actually signs", remedy)
        self.assertIn("--record-only", remedy)
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, remedy)
        self.assertIn("G6", payload["cause"])

    def test_two_open_units_with_unsignable_gate_keep_the_reviewer_scope(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT)
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6", reviewer=TEST_REVIEWER),
            "reviewer_gate_not_allowed")
        self.assert_candidates(details, [
            (UNIT, "active", "G6"),
            (SECOND_UNIT, "active", "G6"),
        ])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])

    def test_completed_unit_with_unsignable_gate_reports_the_ended_unit(self):
        self.start_unit()
        self.set_terminal_status(UNIT, "completed")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G6",
                               reviewer=TEST_REVIEWER),
            "unit_not_found")
        self.assert_candidates(details, [(UNIT, "completed", "G6")])
        self.assertIn("no open work unit", payload["cause"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])


class TaskIsAUnitDiagnosticTests(_ObjectDiagnosticsFixture):
    def test_task_given_a_unit_id_points_at_its_task(self):
        # FIX-717 design v2 §4.4: a unit whose task_id is PREFIX-NNN makes its
        # unit id an alias for that task (covered in
        # test_fix717_task_line_window.AliasIdentityTests). The "task is a
        # work unit id" refusal remains reachable for the third input — a unit
        # id whose task_id is not PREFIX-NNN.
        legacy_task = "rel108.s6.task"
        self.start_unit(task=legacy_task)
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6", task=UNIT), "unit_not_found",
            requested_task=UNIT)
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        self.assertIn(legacy_task, payload["remedy"])
        self.assertIn("--task", payload["remedy"])
        self.assertIn(UNIT, payload["cause"])
        self.assertIn(legacy_task, payload["cause"])


class EndedUnitDiagnosticTests(_ObjectDiagnosticsFixture):
    def test_completed_unit_points_at_record_only(self):
        self.start_unit()
        self.set_terminal_status(UNIT, "completed")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G6"),
            "unit_not_found")
        self.assert_candidates(details, [(UNIT, "completed", "G6")])
        self.assertEqual(
            payload["cause"],
            "task {0} has no open work unit: {1} (completed)".format(TASK, UNIT))
        self.assertIn("--record-only", payload["remedy"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])

    def test_blocked_unit_points_at_resolution_first(self):
        self.start_unit()
        self.set_terminal_status(UNIT, "blocked")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G6"),
            "unit_not_found")
        self.assert_candidates(details, [(UNIT, "blocked", "G6")])
        self.assertIn(
            "loop resume --unit <one of: {0}>".format(UNIT), payload["remedy"])
        self.assertIn(
            "--evidence <project-relative resolution evidence file>",
            payload["remedy"])
        # The rendered command is what the CLI accepts, not an approximation.
        (self.root / "resolution.md").write_text(
            "# resolution\nblocker cleared\n", encoding="utf-8")
        resumed = self.resume_command(UNIT)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)

    def test_multiple_blocked_units_list_every_unit_once(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT)
        self.set_terminal_status(UNIT, "blocked")
        self.set_terminal_status(SECOND_UNIT, "blocked")
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6"), "unit_not_found")
        self.assert_candidates(details, [
            (UNIT, "blocked", "G6"),
            (SECOND_UNIT, "blocked", "G6"),
        ])
        self.assertIn(
            "loop resume --unit <one of: {0}, {1}>".format(UNIT, SECOND_UNIT),
            payload["remedy"])

    def test_completed_and_blocked_mix_offers_both_roads(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT)
        self.set_terminal_status(UNIT, "completed")
        self.set_terminal_status(SECOND_UNIT, "blocked")
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6"), "unit_not_found")
        self.assert_candidates(details, [
            (UNIT, "completed", "G6"),
            (SECOND_UNIT, "blocked", "G6"),
        ])
        self.assertIn("for a completed unit: --record-only", payload["remedy"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])
        self.assertIn(
            "loop resume --unit <one of: {0}>".format(SECOND_UNIT),
            payload["remedy"])

    def test_withdrawn_unit_falls_back_to_declaring_a_new_unit(self):
        self.start_unit()
        self.set_terminal_status(UNIT, "withdrawn")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G6"),
            "unit_not_found")
        self.assert_candidates(details, [(UNIT, "withdrawn", "G6")])
        self.assertIn("withdrawn", payload["cause"])
        self.assertIn("declare a new unit with: loop start", payload["remedy"])


class NoUnitDiagnosticTests(_ObjectDiagnosticsFixture):
    def test_task_without_units_points_at_loop_start(self):
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6"), "unit_not_found")
        self.assertEqual(details.get("candidates"), [], details)
        self.assertIn("loop start", payload["remedy"])
        self.assertIn(TASK, payload["remedy"])
        self.assertIn("--record-only", payload["remedy"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])
        self.assertIn(TASK, payload["cause"])


class AmbiguousUnitDiagnosticTests(_ObjectDiagnosticsFixture):
    def test_multiple_open_units_are_listed(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT)
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G6"), "unit_ambiguous")
        self.assert_candidates(details, [
            (UNIT, "active", "G6"),
            (SECOND_UNIT, "active", "G6"),
        ])
        self.assertEqual(
            payload["cause"],
            "task {0} has 2 open units for this scope: {1} (active), {2} (active)"
            .format(TASK, UNIT, SECOND_UNIT))
        self.assertIn("--unit", payload["remedy"])
        self.assertIn(UNIT, payload["remedy"])
        self.assertIn(SECOND_UNIT, payload["remedy"])


class ScopeMismatchDiagnosticTests(_ObjectDiagnosticsFixture):
    """The sixth design row: every open unit is excluded by a named scope."""

    def test_named_gate_that_no_open_unit_sits_at_names_the_gate(self):
        self.start_unit()
        payload, details = self.assert_diagnostic(
            self.review_record("--gate", "G7"), "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        self.assertIn(
            "no open unit of task {0} sits at gate G7".format(TASK),
            payload["cause"])
        self.assertIn(
            "Re-run with --gate <one of: G6> or drop --gate", payload["remedy"])
        self.assertIn("--record-only", payload["remedy"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])

    def test_open_unit_with_no_unit_at_the_requested_gate_names_only_the_gate(self):
        self.start_unit(UNIT)
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G7"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        cause = payload["cause"]
        self.assertIn("sits at gate G7", cause)
        self.assertNotIn("is open at gate", cause)
        remedy = payload["remedy"]
        self.assertIn("Re-run with --gate <one of: G6>", remedy)
        self.assertNotIn("Re-run with --unit", remedy)
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, remedy)

    def test_named_unit_that_is_not_open_names_the_unit(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT)
        self.set_terminal_status(SECOND_UNIT, "completed")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", SECOND_UNIT, "--gate", "G6"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        self.assertIn(
            "unit {0} is not an open unit of task {1}".format(SECOND_UNIT, TASK),
            payload["cause"])
        self.assertNotIn("sits at gate", payload["cause"])
        self.assertIn(
            "Re-run with --unit <one of: {0}> or drop --unit".format(UNIT),
            payload["remedy"])
        self.assertNotIn("drop --gate", payload["remedy"])
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, payload["remedy"])

    def test_unit_at_another_gate_names_the_gate_that_holds_units(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT, tier="middle", gate="G7")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G7"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [
            (UNIT, "active", "G6"),
            (SECOND_UNIT, "active", "G7"),
        ])
        cause = payload["cause"]
        self.assertIn(
            "unit {0} is open at gate G6, not gate G7".format(UNIT), cause)
        self.assertIn("open at gate G7: {0}".format(SECOND_UNIT), cause)
        remedy = payload["remedy"]
        self.assertIn(
            "Re-run with --unit <one of: {0}> or drop --gate".format(SECOND_UNIT),
            remedy)
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, remedy)

    def test_unknown_unit_suggests_only_units_at_the_requested_open_gate(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT, tier="middle", gate="G7")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", "no-such-unit", "--gate", "G6"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6"), (SECOND_UNIT, "active", "G7")])
        self.assertIn("unit no-such-unit is not an open unit of task " + TASK, payload["cause"])
        remedy = payload["remedy"]
        self.assertIn("Re-run with --unit <one of: {0}> or drop --unit".format(UNIT), remedy)
        self.assertNotIn(SECOND_UNIT, remedy)
        self.assertNotIn("Re-run with --gate", remedy)

    def test_unknown_gate_suggests_only_the_open_gate_of_the_requested_unit(self):
        self.start_unit(UNIT)
        self.start_unit(SECOND_UNIT, tier="middle", gate="G7")
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", UNIT, "--gate", "G9"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6"), (SECOND_UNIT, "active", "G7")])
        self.assertIn("no open unit of task {0} sits at gate G9".format(TASK), payload["cause"])
        remedy = payload["remedy"]
        self.assertIn("Re-run with --gate <one of: G6> or drop --gate", remedy)
        self.assertNotIn("G7", remedy)
        self.assertNotIn("Re-run with --unit", remedy)

    def test_both_parameters_excluding_give_both_sentences(self):
        self.start_unit()
        payload, details = self.assert_diagnostic(
            self.review_record("--unit", "no-such-unit", "--gate", "G7"),
            "unit_scope_mismatch")
        self.assert_candidates(details, [(UNIT, "active", "G6")])
        cause = payload["cause"]
        self.assertIn("unit no-such-unit is not an open unit of task {0}".format(TASK), cause)
        self.assertIn("no open unit of task {0} sits at gate G7".format(TASK), cause)
        remedy = payload["remedy"]
        self.assertIn(
            "Re-run with --unit <one of: {0}> or drop --unit".format(UNIT), remedy)
        self.assertIn("Re-run with --gate <one of: G6> or drop --gate", remedy)
        self.assertIn(loop_workflow._RECORD_ONLY_CONSEQUENCE, remedy)


if __name__ == "__main__":
    unittest.main()
