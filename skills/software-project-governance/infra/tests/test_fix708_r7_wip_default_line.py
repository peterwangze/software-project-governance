"""FIX-708 R7 (design L2): the default WIP line discloses, a project cap denies.

Design basis: redo-rules.r0.md §7 L2 and §9.1 — the default WIP budget
(``WIP_BUDGET_DEFAULTS`` / ``budget_source == "default"``) no longer denies
admission when the tier is at or over the line. It admits, records the
``wip_admit`` event with ``payload.over_default_budget = true`` and the reason
「默认线只披露」. A project override (``budget_source == "project"``) and an
explicit caller override (``budget_source == "explicit"``) still deny: those
are deliberate caps, not the line that would be waived every time.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import loop_admission  # noqa: E402
import loop_event_log  # noqa: E402


def _loop_state(tier, cas_version):
    return {
        "active_loop": True,
        "active_loop_tier": tier,
        "loop_count": 0,
        "last_loop_type": None,
        "agent_phase": "act",
        "iteration_within_inner": 0,
        "pause_points_active": [],
        "last_gate_result": None,
        "fuse": {"max_rounds": 3, "tripped": False},
        "cas_version": cas_version,
    }


def _unit(unit_id, tier, cas_version, status="active"):
    state = _loop_state(tier, cas_version) if status == "active" else {
        "active_loop": False, "active_loop_tier": tier, "loop_count": 0,
        "last_loop_type": None, "agent_phase": "plan", "iteration_within_inner": 0,
        "pause_points_active": [], "last_gate_result": None,
        "fuse": {"max_rounds": 3, "tripped": False},
    }
    return {
        "flow_unit_id": unit_id,
        "task_id": unit_id,
        "parent_unit_id": None,
        "entry_tier": tier,
        "entry_gate": "G6",
        "goal": "Deliver " + unit_id,
        "acceptance": "Its declared behavior is observed",
        "title": unit_id,
        "unit_type": "story",
        "project_type": "game-narrative",
        "derivation_reason": "dotted-id:" + unit_id,
        "loop_state": state,
        "gate_state": {"status": "pending", "gate_id": "G6", "last_result": None, "evidence_refs": []},
        "runtime_status": status,
        "dependencies": [],
        "blockers": [],
    }


def _payload(units):
    return {
        "origin": "native-loop",
        "schema_version": "2.0",
        "runtime_contract": "loop-runtime-contract/v2",
        "runtime_scope": "loop-engineering-runtime",
        "workflow_model": "loop-engineering",
        "contract_source": "loop-runtime-contract-v2",
        "migration_version": "0.67.0",
        "migration_plan_hash": "a" * 64,
        "migration_timestamp": "2026-07-23T00:00:00Z",
        "decomposition_confirmed": True,
        "flow_units": units,
        "no_overclaim_boundary": [],
    }


class WipDefaultLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.runtime = self.gov / "flow-unit-runtime.json"
        self.log = self.gov / "loop-event-log.jsonl"

    def write(self, units):
        self.runtime.write_text(json.dumps(_payload(units)), encoding="utf-8")

    def project_budget(self, **budgets):
        (self.gov / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": budgets, "history": []}),
            encoding="utf-8")

    def test_over_default_budget_admits_with_a_disclosure(self):
        self.write([_unit("holder-%d" % n, "inner", 1) for n in range(6)])
        result = loop_admission.check_wip_budget("inner", runtime_file=self.runtime,
                                                 unit_id="candidate", log_path=self.log)
        self.assertTrue(result.admitted)
        self.assertEqual((result.active_count, result.budget, result.budget_source), (6, 5, "default"))
        self.assertEqual(result.event["event_type"], "wip_admit")
        self.assertIs(result.event["payload"]["over_default_budget"], True)
        self.assertIn("默认线只披露", result.reason)
        self.assertEqual(loop_event_log.read_events(log_path=self.log)[-1], result.event)

    def test_default_line_admission_uses_wip_admit_and_keeps_the_facts(self):
        self.write([_unit("holder-%d" % n, "inner", 1) for n in range(5)]
                   + [_unit("candidate", "inner", 0, status="dormant")])
        result = loop_admission.check_admission("candidate", runtime_file=self.runtime,
                                                log_path=self.log)
        self.assertTrue(result.admitted)
        self.assertEqual(result.blocking_dependencies, [])
        self.assertEqual([event["event_type"] for event in result.events], ["wip_admit"])
        self.assertIs(result.events[0]["payload"]["over_default_budget"], True)
        # FIX-708 R7N N-5: pin the counted facts of an over-line admission —
        # active_count is the measured occupancy, active_count_after the
        # admitted total.
        self.assertEqual(result.events[0]["payload"]["active_count"], 5)
        self.assertEqual(result.events[0]["payload"]["active_count_after"], 6)
        self.assertIn("默认线只披露", result.reason)
        self.assertEqual(loop_event_log.read_events(log_path=self.log), result.events)

    def test_project_override_still_denies_the_same_tier(self):
        self.write([_unit("holder-%d" % n, "inner", 1) for n in range(5)]
                   + [_unit("candidate", "inner", 0, status="dormant")])
        self.project_budget(inner=5)
        result = loop_admission.check_admission("candidate", runtime_file=self.runtime,
                                                log_path=self.log)
        self.assertFalse(result.admitted)
        self.assertEqual(result.events[-1]["event_type"], "wip_deny")
        self.assertEqual((result.events[-1]["payload"]["effective_budget"],
                          result.events[-1]["payload"]["budget_source"]), (5, "project"))
        self.assertIn("budget_source=project", result.reason)

    def test_project_config_without_this_tier_keeps_the_default_line(self):
        # FIX-708 R7N N-10: a project config only overrides the tiers it
        # names. A tier without an override stays on the disclosure-only
        # default line even while the project file exists.
        self.write([_unit("holder-%d" % n, "inner", 1) for n in range(5)])
        self.project_budget(outer=1)
        result = loop_admission.check_wip_budget("inner", runtime_file=self.runtime,
                                                 unit_id="candidate", log_path=self.log)
        self.assertTrue(result.admitted)
        self.assertEqual((result.budget, result.budget_source, result.active_count),
                         (5, "default", 5))
        self.assertEqual(result.event["event_type"], "wip_admit")
        self.assertIs(result.event["payload"]["over_default_budget"], True)
        # FIX-708 RNB2 (R7N review N-2): prove the config was really read —
        # the tier it names resolves to the project override.
        named = loop_admission.check_wip_budget("outer", runtime_file=self.runtime)
        self.assertEqual((named.budget, named.budget_source), (1, "project"))

    def test_explicit_caller_override_still_denies(self):
        self.write([_unit("holder-%d" % n, "inner", 1) for n in range(2)])
        result = loop_admission.check_wip_budget("inner", runtime_file=self.runtime,
                                                 budgets={"inner": 2})
        self.assertFalse(result.admitted)
        self.assertEqual((result.budget, result.budget_source), (2, "explicit"))
        self.assertEqual(result.event["event_type"], "wip_deny")


if __name__ == "__main__":
    unittest.main()
