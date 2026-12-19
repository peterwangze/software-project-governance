"""Ordinary first work must preserve the registered unit until it wins admission."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))
import loop_paro_engine
import loop_workflow


class DormantFirstStepTests(unittest.TestCase):
    """Dormant first-step atomicity under a class-level project cap.

    FIX-708 R7 (design §7 L2, DEC-639/P11): this class-level fixture applies
    a project override (inner=5) for every test in the class, so every
    first-work check in the class runs against the project cap. The default
    line would only disclose; the lost-slot scenario
    (test_real_competing_writer_wins_last_slot_without_activating_loser)
    needs a real denial, which now only the project cap supplies.
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = loop_workflow.runtime_path(self.root)
        self.log = self.runtime.with_name("loop-event-log.jsonl")
        self.start("source", check_command=[sys.executable, "-c", "print('ready')"], expect_output="ready")
        self.start("deferred", dependencies=["source"])
        # Class-level project override; see the class docstring.
        (self.runtime.parent / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"inner": 5}, "history": []}), encoding="utf-8")

    def start(self, unit, **fields):
        return loop_workflow.start(self.root, unit_id=unit, tier="inner", gate=None,
                                   goal="Work on " + unit, acceptance="Check the result", **fields)

    def certify_source(self):
        self.assertEqual(loop_workflow.verify_command(self.root, "source")["decision"], "exit")
        unit = self.unit("deferred")
        self.assertEqual(unit["runtime_status"], "dormant")
        self.assertNotIn("cas_version", unit["loop_state"])

    def unit(self, name):
        return next(u for u in json.loads(self.runtime.read_bytes())["flow_units"] if u["flow_unit_id"] == name)

    def snapshot(self):
        return self.runtime.read_bytes(), self.log.read_bytes()

    def new_events(self, before, unit):
        actual = self.log.read_bytes()
        self.assertTrue(actual.startswith(before))
        return [event for event in map(json.loads, actual[len(before):].splitlines()) if event["unit_id"] == unit]

    def test_unfinished_dependency_and_illegal_phase_leave_no_work(self):
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "source"):
            loop_workflow.step(self.root, "deferred", "act")
        self.assertEqual(self.snapshot(), before)
        self.certify_source()
        before = self.snapshot()
        for phase in ("observe", "reflect"):
            with self.subTest(phase=phase):
                with self.assertRaises(ValueError):
                    loop_workflow.step(self.root, "deferred", phase)
                self.assertEqual(self.snapshot(), before)

    def test_first_act_records_one_admission_and_exact_replay_is_read_only(self):
        self.certify_source()
        before = self.log.read_bytes()
        worked = loop_workflow.step(self.root, "deferred", "act")
        self.assertEqual((worked["runtime_status"], worked["loop_state"]["cas_version"]), ("active", 1))
        events = self.new_events(before, "deferred")
        self.assertEqual([(e["event_type"], e.get("cas_version")) for e in events],
                         [("phase_enter", 0), ("wip_admit", None), ("phase_transition", 1)])
        self.assertEqual(len({e["event_id"] for e in events}), 3)
        committed = self.snapshot()
        self.assertEqual(loop_workflow.step(self.root, "deferred", "act"), worked)
        self.assertEqual(self.snapshot(), committed)
        next_step = loop_workflow.step(self.root, "deferred", "observe")
        self.assertEqual(next_step["loop_state"]["cas_version"], 2)
        self.assertEqual([e["event_type"] for e in self.new_events(committed[1], "deferred")],
                         ["phase_transition"])

    def test_first_step_reports_a_missing_activation_event_after_real_commit(self):
        from cli_diagnostics import Refusal
        import loop_event_log

        self.certify_source()
        before = self.log.read_bytes()
        append = loop_event_log.append_event

        def fail_activation(event, **kwargs):
            if event["event_type"] == "phase_enter":
                raise OSError("activation event unavailable")
            return append(event, **kwargs)

        with patch.object(loop_event_log, "append_event", side_effect=fail_activation):
            with self.assertRaises(Refusal) as refused:
                loop_workflow.step(self.root, "deferred", "act")
        detail = refused.exception.details
        self.assertIs(detail["state_committed"], True)
        self.assertEqual(self.unit("deferred")["loop_state"]["cas_version"], 1)
        missing, *confirmed = detail["events"]
        self.assertEqual((missing["event_type"], missing["status"]), ("phase_enter", "unconfirmed"))
        self.assertIn("activation event unavailable", missing["error"])
        actual = self.new_events(before, "deferred")
        self.assertEqual([e["event_type"] for e in actual], ["wip_admit", "phase_transition"])
        self.assertEqual([(r["event_id"], r["status"]) for r in confirmed],
                         [(e["event_id"], "confirmed") for e in actual])

    def test_source_receipt_withdrawn_before_commit_does_not_activate(self):
        self.certify_source()
        receipt = self.runtime.parent / self.unit("source")["gate_history"][-1]["evidence_ref"]
        native = loop_paro_engine.apply_transition

        def withdraw_then_commit(*args, **kwargs):
            receipt.rename(receipt.with_suffix(".withdrawn"))
            return native(*args, **kwargs)

        before = self.snapshot()
        with patch.object(loop_paro_engine, "apply_transition", side_effect=withdraw_then_commit):
            with self.assertRaisesRegex(ValueError, "source"):
                loop_workflow.step(self.root, "deferred", "act")
        self.assertFalse(receipt.exists())
        self.assertEqual(self.snapshot(), before)

    def test_real_competing_writer_wins_last_slot_without_activating_loser(self):
        self.certify_source()
        self.start("peer")
        occupants = ["seat-" + str(n) for n in range(4)]
        for unit in occupants:
            self.start(unit)
            loop_workflow.step(self.root, unit, "act")
        native = loop_paro_engine.apply_transition
        # Run the separately supported direct writer before the CLI's actual CAS.
        # It intentionally does not need the workflow lock held by step.
        def peer_then_commit(*args, **kwargs):
            code = ("import json, os, sys; sys.path.insert(0, sys.argv[1]); "
                    "from loop_paro_engine import apply_transition; "
                    "r = apply_transition('peer', 'act', runtime_file=sys.argv[2], event_log=True); "
                    "print(json.dumps([os.getpid(), r.success, r.reason]))")
            proc = subprocess.run([sys.executable, "-B", "-c", code, str(INFRA), str(self.runtime)],
                                  cwd=self.root, capture_output=True, check=True, timeout=30)
            pid, success, reason = json.loads(proc.stdout)
            self.assertNotEqual(pid, os.getpid())
            self.assertTrue(success, reason)
            return native(*args, **kwargs)

        original = self.unit("deferred")
        log = self.log.read_bytes()
        with patch.object(loop_paro_engine, "apply_transition", side_effect=peer_then_commit):
            with self.assertRaises(ValueError) as denial:
                loop_workflow.step(self.root, "deferred", "act")
        for unit in [*occupants, "peer"]:
            self.assertIn(unit, str(denial.exception))
        self.assertEqual(self.unit("deferred"), original)
        self.assertEqual(self.unit("peer")["loop_state"]["cas_version"], 1)
        self.assertEqual([e["event_type"] for e in self.new_events(log, "deferred")], ["wip_deny"])
        self.assertEqual([e["event_type"] for e in self.new_events(log, "peer")], ["wip_admit", "phase_transition"])
