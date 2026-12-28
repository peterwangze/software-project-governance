"""Tests for the persistent PARO state machine + CAS writer (FEAT-005, ADR-014 §3).

These tests are the load-bearing verification for FEAT-005:

  - **Legal transitions**: each of the 6 forward + 3 terminal transitions
    succeeds via :func:`apply_transition` and produces the correct §3.2 side
    effects (agent_phase, loop_count±, gate_state, fuse, cas_version).
  - **Illegal transitions rejected**: plan→observe (skip act), act→plan
    (reverse), observe→act (reverse), etc.
  - **CAS conflict**: two concurrent writes to the same unit (the second write
    simulated by committing a transition between the first writer's read and
    write) → the second fails with ``STATUS_CONFLICT``.
  - **CAS atomicity**: temp-file + ``os.replace`` → the file is either old or
    new, never partial/torn.
  - **cas_version monotonic**: each transition increments by exactly 1.
  - **Activation**: entry→plan sets ``cas_version = 0``, ``loop_count = 0``,
    ``fuse.tripped = false``.
  - **Restart recovery**: write state, "restart" (re-read), verify recovered
    state matches; state-ahead-of-log case (no log → trust state).
  - **Validator extension**: active unit without cas_version → FAIL; dormant
    without cas_version → PASS; cas_version as bool → FAIL.
  - **Unification preserved**: every transition keeps
    ``last_gate_result == gate_state.last_result``.
  - **Threading test (CAS correctness)**: multiple threads
    :func:`apply_transition` the same unit → exactly ONE succeeds per
    cas_version, the rest get CONFLICT — no lost updates.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_loop_paro_engine.py -v
"""

import copy
import json
import multiprocessing
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import loop_paro_engine as paro  # noqa: E402
from checks import flow_unit_runtime_v2  # noqa: E402

# A valid 64-lowercase-hex SHA-256 placeholder (shape-correct).
_VALID_PLAN_HASH = "a" * 64

# A canonical small fuse for the Inner tier (registry: FUSE-INNER-DEFAULT = 5).
# Tests use max_rounds=3 to keep the iterate/escalate boundary crisp.
_TEST_MAX_ROUNDS = 3


# ═══════════════════════════════════════════════════════════════════════════
# Payload builders (mirror the shapes in test_flow_unit_runtime_v2.py)
# ═══════════════════════════════════════════════════════════════════════════


def _dormant_loop_state():
    """A canonical 9-field DORMANT loop_state (as migration writes them)."""
    return {
        "active_loop": False,
        "active_loop_tier": None,
        "loop_count": 0,
        "last_loop_type": None,
        "agent_phase": "plan",
        "iteration_within_inner": 0,
        "pause_points_active": [],
        "last_gate_result": None,
        "fuse": {"max_rounds": _TEST_MAX_ROUNDS, "tripped": False},
    }


def _active_loop_state(agent_phase="plan", loop_count=0, cas_version=0,
                       last_gate_result=None, fuse_tripped=False,
                       tier="inner", max_rounds=_TEST_MAX_ROUNDS):
    """A canonical ACTIVE loop_state WITH cas_version (FEAT-005 field)."""
    return {
        "active_loop": True,
        "active_loop_tier": tier,
        "loop_count": loop_count,
        "last_loop_type": None,
        "agent_phase": agent_phase,
        "iteration_within_inner": loop_count,
        "pause_points_active": [],
        "last_gate_result": last_gate_result,
        "fuse": {"max_rounds": max_rounds, "tripped": fuse_tripped},
        "cas_version": cas_version,
    }


def _valid_gate_state(status="pending", gate_id="G6", last_result=None):
    return {
        "status": status,
        "gate_id": gate_id,
        "last_result": last_result,
        "evidence_refs": [],
    }


def _valid_unit(unit_id="shitu.story.Skeleton", runtime_status="dormant",
                loop_state=None, gate_state=None):
    """A valid v2 flow unit. Defaults to a dormant (pre-activation) unit."""
    if loop_state is None:
        loop_state = _dormant_loop_state()
    if gate_state is None:
        gate_state = _valid_gate_state(last_result=loop_state.get("last_gate_result"))
    return {
        "flow_unit_id": unit_id, "task_id": unit_id, "parent_unit_id": None,
        "entry_tier": loop_state.get("active_loop_tier") or "inner", "entry_gate": gate_state["gate_id"],
        "goal": "Deliver the unit", "acceptance": "Its declared behavior is observed",
        "title": "Skeleton story unit",
        "unit_type": "story",
        "project_type": "game-narrative",
        "derivation_reason": "dotted-id:" + unit_id,
        "loop_state": loop_state,
        "gate_state": gate_state,
        "runtime_status": runtime_status,
        "dependencies": [],
        "blockers": [],
    }


def _valid_payload(units=None):
    """A valid v2 runtime payload (passes both the 0.67.0 and FEAT-005 validators)."""
    if units is None:
        units = [_valid_unit()]
    return {
        "origin": "native-loop",
        "schema_version": "2.0",
        "runtime_contract": "loop-runtime-contract/v2",
        "runtime_scope": "loop-engineering-runtime",
        "workflow_model": "loop-engineering",
        "contract_source": "loop-runtime-contract-v2",
        "migration_version": "0.67.0",
        "migration_plan_hash": _VALID_PLAN_HASH,
        "migration_timestamp": "2026-07-23T00:00:00Z",
        "decomposition_confirmed": True,
        "flow_units": units,
        "no_overclaim_boundary": [
            "Loop Runtime Contract v2 does not activate execution engine.",
            "RISK-037 remains open until 0.68.0 execution engine and 0.69.0 external validation.",
            "RISK-042 remains open until 0.69.0 external validation (VAL-008/VAL-009).",
        ],
    }


def _write_payload(tmpdir, payload):
    """Write ``payload`` to ``flow-unit-runtime.json`` under ``tmpdir``; return Path."""
    runtime_path = Path(tmpdir) / "flow-unit-runtime.json"
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    return runtime_path


def _activated_payload(unit_id="shitu.story.Skeleton", tier="inner",
                       max_rounds=_TEST_MAX_ROUNDS):
    """A payload with one unit already ACTIVATED (entry→plan done, cas_version=0)."""
    unit = _valid_unit(
        unit_id=unit_id,
        runtime_status="active",
        loop_state=_active_loop_state(agent_phase="plan", loop_count=0, cas_version=0,
                                      tier=tier, max_rounds=max_rounds),
    )
    return _valid_payload(units=[unit])


# ═══════════════════════════════════════════════════════════════════════════
# 1. Pure validator: legal + illegal transitions (no I/O)
# ═══════════════════════════════════════════════════════════════════════════


def _race_first_transition(runtime, journal, uid, barrier, queue):
    # Reach CAS from the same pre-commit snapshot in separate interpreters.
    def rendezvous(unit, event):
        barrier.wait(timeout=15)
        return unit

    result = paro.apply_transition(uid, "act", runtime_file=runtime, event_log=journal,
                                   side_effects=rendezvous)
    queue.put((uid, result.status, result.reason))


class FirstWorkQuotaTests(unittest.TestCase):
    """First-work quota behavior under one class-level runtime location.

    FIX-708 R7 (RNB2 follow-up): the class-level setUp keeps the runtime
    file at ``.governance/flow-unit-runtime.json`` so a project override can
    be read; tests that need a real denial write
    ``.governance/loop-wip-budget.json``, while the default-line tests leave
    it absent.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        # FIX-708 R7: keep the runtime at its standard location so a project
        # cap can be read from ``.governance/loop-wip-budget.json``.
        self.runtime = _write_payload(self.root / ".governance",
                                      _valid_payload([_valid_unit(k) for k in ("a", "b")]))
        self.log = self.runtime.with_name("loop-event-log.jsonl")
        for uid in ("a", "b"):
            result = paro.activate_unit(uid, runtime_file=self.runtime, tier="outer",
                                        fuse_max_rounds=3, event_log=self.log)
            self.assertTrue(result.success, result.reason)

    def step(self, uid, phase, **kwargs):
        return paro.apply_transition(uid, phase, runtime_file=self.runtime,
                                     **({"event_log": self.log} | kwargs))

    def events(self):
        import loop_event_log
        return loop_event_log.read_events(log_path=self.log)

    def test_first_continued_over_default_line_admits_and_discloses(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): outer's default line is 1;
        # the second continued unit is admitted with a disclosure instead of
        # being denied, and the withdrawal still releases the slot accounting.
        import loop_admission
        import loop_event_log
        first = loop_admission.check_wip_budget("outer", runtime_file=self.runtime)
        self.assertEqual((first.active_count, first.admitted), (0, True))
        self.assertTrue(self.step("a", "act").success)
        self.assertTrue(self.step("a", "observe").success)
        admitted = self.step("b", "act")
        self.assertTrue(admitted.success, admitted.reason)
        self.assertTrue(self.step("a", "withdrawn").success)
        self.assertTrue(self.step("b", "observe").success)
        events = self.events()
        self.assertEqual([(r["unit_id"], r["event_type"]) for r in events if r["event_type"].startswith("wip_")],
                         [("a", "wip_admit"), ("b", "wip_admit")])
        disclosure = next(r for r in events if r["unit_id"] == "b" and r["event_type"] == "wip_admit")
        self.assertIs(disclosure["payload"]["over_default_budget"], True)
        self.assertEqual(disclosure["payload"]["occupants"], ["a"])
        self.assertIn("默认线只披露", disclosure["reason"])
        for uid in ("a", "b"):
            rows = [r for r in events if r["unit_id"] == uid]
            self.assertEqual(loop_event_log.check_cas_monotonicity(rows) + loop_event_log.check_phase_legality(rows), [])

    def _race(self, units):
        ctx = multiprocessing.get_context("spawn")
        barrier, queue = ctx.Barrier(2), ctx.Queue()
        workers = [ctx.Process(target=_race_first_transition,
                               args=(self.runtime, self.log, uid, barrier, queue)) for uid in units]
        for child in workers:
            child.start()
        try:
            for child in workers:
                child.join(20)
                self.assertEqual(child.exitcode, 0)
            return [queue.get(timeout=3) for _ in workers]
        finally:
            for child in workers:
                if child.is_alive():
                    child.terminate()
                    child.join(5)
            queue.close()

    def test_different_processes_over_the_default_line_both_commit_with_disclosure(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): both first-work transitions
        # commit over outer's default line of 1; exactly the second one sees
        # the line already exceeded and records the disclosure.
        results = self._race(("a", "b"))
        self.assertEqual([status for _, status, _ in results], [paro.STATUS_SUCCESS, paro.STATUS_SUCCESS])
        events = self.events()
        self.assertCountEqual([r["event_type"] for r in events],
                              ["phase_enter", "phase_enter", "phase_transition", "phase_transition",
                               "wip_admit", "wip_admit"])
        admitted = [r for r in events if r["event_type"] == "wip_admit"]
        disclosures = [r for r in admitted if r["payload"].get("over_default_budget")]
        self.assertEqual(len(disclosures), 1)
        self.assertEqual(disclosures[0]["payload"]["occupants"], [next(
            uid for uid in ("a", "b") if uid != disclosures[0]["unit_id"])])
        # FIX-708 R7N N-4: the committed bytes must be built from the
        # under-lock re-read — both units keep their own CAS advance. A stale
        # pre-lock snapshot would drop one of the two versions to 0.
        versions = {unit["flow_unit_id"]: unit["loop_state"]["cas_version"]
                    for unit in json.loads(self.runtime.read_bytes())["flow_units"]}
        self.assertEqual(versions, {"a": 1, "b": 1})

    def test_same_unit_contention_reports_cas_not_budget(self):
        results = self._race(("a", "a"))
        self.assertCountEqual([status for _, status, _ in results], [paro.STATUS_SUCCESS, paro.STATUS_CONFLICT])
        self.assertCountEqual([r["event_type"] for r in self.events()],
                              ["phase_enter", "phase_enter", "phase_transition", "wip_admit"])

    def test_ordinary_callback_cannot_redirect_work(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        for full in (False, True):
            self.runtime.write_bytes(original)
            self.log.write_bytes(journal)
            if full:
                self.assertTrue(self.step("a", "act").success)
            before, history = self.runtime.read_bytes(), self.log.read_bytes()
            for section, field, value in ((None, "runtime_status", "dormant"), (None, "parent_unit_id", "a"),
                                          ("loop_state", "active_loop_tier", "inner"),
                                          ("loop_state", "agent_phase", "observe"), ("loop_state", "active_loop", 1)):
                with self.subTest(full=full, field=field):
                    def change(unit, event):
                        (unit[section] if section else unit)[field] = value
                        return unit
                    result = self.step("b", "act", side_effects=change)
                    self.assertEqual(result.status, paro.STATUS_ILLEGAL)
                    self.assertIn(field, result.reason)
                    self.assertEqual(self.runtime.read_bytes(), before)
                    self.assertEqual(self.log.read_bytes(), history)
        self.runtime.write_bytes(original)
        self.log.write_bytes(journal)
        self.assertTrue(self.step("b", "act").success)
        self.assertTrue(self.step("b", "observe").success)
        before, history = self.runtime.read_bytes(), self.log.read_bytes()
        def redirect(unit, event):
            unit["loop_state"]["active_loop_tier"] = "inner"
            return unit
        result = self.step("b", "reflect", event={"gate_result": "APPROVED"}, side_effects=redirect)
        self.assertEqual(result.status, paro.STATUS_ILLEGAL)
        self.assertEqual((self.runtime.read_bytes(), self.log.read_bytes()), (before, history))

    def test_bad_active_version_keeps_measurement_unknown_and_log_unchanged(self):
        import loop_admission
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        absent = object()
        for version in (absent, None, True, False, -1, 1.0, "1"):
            with self.subTest(version=version):
                state = json.loads(original)
                loop = state["flow_units"][0]["loop_state"]
                if version is absent:
                    del loop["cas_version"]
                else:
                    loop["cas_version"] = version
                self.runtime.write_text(json.dumps(state), encoding="utf-8")
                before = self.runtime.read_bytes()
                measurements = [
                    loop_admission.evaluate_wip_budget(state, "outer"),
                    loop_admission.check_wip_budget("outer", runtime_file=self.runtime, log_path=self.log),
                ]
                for result in measurements:
                    self.assertFalse(result.admitted)
                    self.assertIsNone(result.active_count)
                    self.assertIsNone(result.event)
                    self.assertIn("a: loop_state.cas_version", result.reason)
                self.assertIn(self.runtime.name, measurements[1].reason)
                self.assertFalse(self.step("b", "act").success)
                self.assertEqual((self.runtime.read_bytes(), self.log.read_bytes()), (before, journal))
        # A real dependency block remains the first reason for this candidate.
        state["flow_units"][1]["dependencies"] = ["a"]
        self.runtime.write_text(json.dumps(state), encoding="utf-8")
        dependency = loop_admission.check_admission("b", runtime_file=self.runtime, log_path=self.log)
        self.assertEqual(dependency.blocking_dependencies, ["a"])
        self.assertIsNone(dependency.wip_active_count)
        self.assertEqual([event["event_type"] for event in dependency.events], ["dependency_block"])
        self.assertEqual(self.events()[-1]["event_type"], "dependency_block")

    def test_parsed_bad_shape_is_distinct_from_io_warning(self):
        import loop_admission
        journal = self.log.read_bytes()
        for state in (None, [], {}, {"origin": "native-loop", "flow_units": {}}):
            with self.subTest(state=state):
                raw = json.dumps(state).encode()
                self.runtime.write_bytes(raw)
                result = loop_admission.check_wip_budget("outer", runtime_file=self.runtime, log_path=self.log)
                self.assertFalse(result.admitted)
                self.assertIsNone(result.active_count)
                self.assertIsNone(result.event)
                self.assertIn(self.runtime.name, result.reason)
                self.assertEqual((self.runtime.read_bytes(), self.log.read_bytes()), (raw, journal))
        with patch.object(Path, "read_text", side_effect=PermissionError("fixture read denied")):
            for tier, allowed in (("outer", True), ("undefined", False)):
                result = loop_admission.check_wip_budget(tier, runtime_file=self.runtime, log_path=self.log)
                self.assertIs(result.admitted, allowed)
                self.assertIsNone(result.active_count)
                self.assertIsNone(result.event)
                self.assertIn("unknown", result.reason)
        self.assertEqual(self.log.read_bytes(), journal)

    def test_locked_source_changes_and_learning_merge_are_type_aware(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        replace = paro._atomic_replace_bytes
        for mode in ("source changed type", "new learning"):
            with self.subTest(mode=mode):
                state = json.loads(original)
                state["flow_units"][0]["test_value"] = 1
                self.runtime.write_text(json.dumps(state), encoding="utf-8")
                self.log.write_bytes(journal)
                def concurrent_feedback(candidate, event):
                    if mode == "source changed type":
                        state["flow_units"][0]["test_value"] = True
                    else:
                        state["flow_units"][0]["learning"] = [{
                            "id": "feedback", "unit": "a", "kind": "note", "gate": "G6", "iteration": 0,
                            "attempt": 0, "observation": "checked", "action": "run", "validation": "passed",
                            "evidence": "note.txt", "sha256": "a" * 64,
                        }]
                    self.runtime.write_text(json.dumps(state), encoding="utf-8")
                    return candidate
                def save_then_fail(path, data):
                    replace(path, data)
                    raise OSError("post-write failure")
                with patch.object(paro, "_atomic_replace_bytes", side_effect=save_then_fail):
                    result = self.step("a", "act", side_effects=concurrent_feedback)
                if mode == "source changed type":
                    self.assertEqual(result.status, paro.STATUS_CONFLICT)
                    self.assertEqual(self.log.read_bytes(), journal)
                    self.assertIs(json.loads(self.runtime.read_bytes())["flow_units"][0]["test_value"], True)
                else:
                    self.assertTrue(result.success, result.reason)
                    self.assertIs(result.diagnostics["state_committed"], True)
                    updated = json.loads(self.runtime.read_bytes())["flow_units"][0]
                    self.assertEqual(updated["learning"], state["flow_units"][0]["learning"])
                    self.assertEqual(result.unit, updated)
                    self.assertEqual(updated["loop_state"]["cas_version"], 1)

    def test_versioned_receipt_readback_preserves_json_types_and_identity(self):
        import loop_event_log
        append = loop_event_log.append_event
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        for field, expected in (("cas_version", "inconsistent"), ("from_version", "inconsistent"),
                                ("payload", "inconsistent"), ("duplicate", "inconsistent"),
                                ("event_id", "unconfirmed"), ("reordered", "confirmed")):
            with self.subTest(field=field):
                self.runtime.write_bytes(original)
                self.log.write_bytes(journal)
                def write_then_fail(row, *, log_path):
                    if row["event_type"] != "phase_transition":
                        return append(row, log_path=log_path)
                    if field == "duplicate":
                        append(row, log_path=log_path)
                    elif field == "reordered":
                        with log_path.open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps(dict(reversed(row.items()))) + "\n")
                        raise OSError("written reordered")
                    elif field == "event_id":
                        row["event_id"] = "different-from-the-original"
                    elif field == "payload":
                        row["payload"]["loop_count"] = False
                    else:
                        row[field] = field == "cas_version"
                    append(row, log_path=log_path)
                    raise OSError("uncertain append")
                with patch.object(loop_event_log, "append_event", side_effect=write_then_fail):
                    result = self.step("a", "act")
                self.assertTrue(result.success)
                self.assertIs(result.diagnostics["state_committed"], True)
                first, second = result.diagnostics["events"]
                self.assertEqual((first["status"], second["status"]), ("confirmed", expected))
                written = [r for r in self.events() if r["event_id"] == second["event_id"]]
                self.assertEqual(len(written), {"duplicate": 2, "event_id": 0}.get(field, 1))
                if field in ("cas_version", "from_version"):
                    self.assertIs(type(written[0][field]), bool)

    def test_replacement_readback_preserves_types_and_unique_target(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        replace = paro._atomic_replace_bytes
        for mode in ("changed-new", "changed-old", "duplicate", "reformatted"):
            with self.subTest(mode=mode):
                self.runtime.write_bytes(original)
                self.log.write_bytes(journal)
                def write_then_fail(path, data):
                    state = json.loads(original if mode == "changed-old" else data)
                    target = state["flow_units"][0]
                    if mode.startswith("changed"):
                        target["loop_state"]["cas_version"] = mode == "changed-new"
                    elif mode == "duplicate":
                        state["flow_units"].append(dict(target))
                    replace(path, json.dumps(state).encode())
                    raise OSError("uncertain replacement")
                with patch.object(paro, "_atomic_replace_bytes", side_effect=write_then_fail):
                    result = self.step("a", "act")
                if mode == "reformatted":
                    self.assertTrue(result.success)
                    self.assertIs(result.diagnostics["state_committed"], True)
                    self.assertEqual([e["event_type"] for e in self.events()[-2:]], ["wip_admit", "phase_transition"])
                else:
                    self.assertEqual(result.status, paro.STATUS_ERROR)
                    self.assertIsNone(result.diagnostics["state_committed"])
                    self.assertIsNone(result.diagnostics["new_cas_version"])
                    self.assertEqual(self.log.read_bytes(), journal)
                    if mode.startswith("changed"):
                        self.assertIs(type(json.loads(self.runtime.read_bytes())["flow_units"][0]["loop_state"]["cas_version"]), bool)

    def test_unprovable_parent_exclusion_returns_no_measurement_or_audit(self):
        import loop_admission
        self.assertTrue(self.step("a", "act").success)
        snapshot = json.loads(self.runtime.read_bytes())
        snapshot["flow_units"].append(_valid_unit("grand"))
        absent = object()
        cases = (("self cycle", {"b": "b"}, "b -> b"),
                 ("candidate cycle", {"b": "a", "a": "b"}, "b -> a -> b"),
                 ("ancestor cycle", {"b": "a", "a": "grand", "grand": "a"}, "b -> a -> grand -> a"),
                 ("missing ancestor", {"b": "a", "a": "absent"}, "b -> a -> absent"),
                 ("missing field", {"b": "a", "a": absent}, "missing parent_unit_id at b -> a"),
                 ("missing candidate field", {"b": absent}, "missing parent_unit_id at b"),
                 ("bad value", {"b": "a", "a": []}, "invalid parent_unit_id at b -> a"),
                 ("empty reference", {"b": ""}, "invalid parent_unit_id at b"))
        journal = self.log.read_bytes()
        for name, edges, diagnostic_path in cases:
            with self.subTest(name=name):
                state = json.loads(json.dumps(snapshot))
                for unit in state["flow_units"]:
                    uid = unit["flow_unit_id"]
                    if uid in edges and edges[uid] is absent:
                        del unit["parent_unit_id"]
                    elif uid in edges:
                        unit["parent_unit_id"] = edges[uid]
                self.runtime.write_text(json.dumps(state), encoding="utf-8")
                before = self.runtime.read_bytes()
                new_log = self.root / "uncreated-budget.jsonl"
                for measured in (
                    loop_admission.evaluate_wip_budget(state, "outer", unit_id="b"),
                    loop_admission.check_wip_budget("outer", runtime_file=self.runtime, unit_id="b", log_path=new_log),
                ):
                    self.assertFalse(measured.admitted)
                    self.assertIsNone(measured.active_count)
                    self.assertIsNone(measured.event)
                    self.assertIn(diagnostic_path, measured.reason)
                    self.assertIn("parent", measured.reason)
                advisory = loop_admission.check_admission("b", runtime_file=self.runtime, log_path=self.log)
                self.assertFalse(advisory.admitted)
                self.assertIsNone(advisory.wip_active_count)
                self.assertEqual(advisory.events, [])
                self.assertFalse(self.step("b", "act").success)
                self.assertEqual(self.runtime.read_bytes(), before)
                self.assertEqual(self.log.read_bytes(), journal)
                self.assertFalse(new_log.exists())
                self.assertFalse(new_log.with_suffix(".jsonl.lock").exists())
        state = json.loads(json.dumps(snapshot))
        state["flow_units"][1].update(parent_unit_id="b", dependencies=["a"])
        self.runtime.write_text(json.dumps(state), encoding="utf-8")
        blocked = loop_admission.check_admission("b", runtime_file=self.runtime, log_path=self.log)
        self.assertEqual(blocked.blocking_dependencies, ["a"])
        self.assertEqual([e["event_type"] for e in blocked.events], ["dependency_block"])
        self.assertEqual(len(self.log.read_bytes().splitlines()), len(journal.splitlines()) + 1)
        self.assertEqual(self.events()[-1], blocked.events[0])

    def test_only_the_requested_parent_chain_is_excluded(self):
        import loop_admission
        self.assertTrue(self.step("a", "act").success)
        state = json.loads(self.runtime.read_bytes())
        a, b = state["flow_units"]
        b["parent_unit_id"] = "a"
        sibling = _valid_unit("sibling", runtime_status="active", loop_state=_active_loop_state(cas_version=1, tier="outer"))
        sibling["parent_unit_id"] = "a"
        state["flow_units"].append(sibling)
        def measure(uid, parent=None):
            return loop_admission.evaluate_wip_budget(state, "outer", unit_id=uid, enclosing_unit=parent)
        self.assertEqual(measure("b").occupants, ["sibling"])
        self.assertEqual(measure("new", "a").occupants, ["sibling"])
        self.assertEqual(measure("new").occupants, ["a", "sibling"])
        for invalid in ("unknown", "", False):
            with self.subTest(parent=invalid):
                result = measure("new", invalid)
                self.assertIsNone(result.active_count)
                self.assertIsNone(result.event)
        # The explicit parent takes precedence over an existing candidate's stored parent.
        self.assertEqual(measure("b", "sibling").occupants, [])
        a["parent_unit_id"] = "a"
        b["parent_unit_id"] = None
        self.assertEqual(measure("b").occupants, ["a", "sibling"])
        self.assertEqual(measure(None).occupants, ["a", "sibling"])

    def test_escape_in_runtime_readback_preserves_original_error_and_site(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        atomic = paro._atomic_replace_bytes
        for changed in (chr(0xd83d), chr(0xde00), 1):
            with self.subTest(changed=ascii(changed)):
                state = json.loads(original)
                state["flow_units"][0]["probe_flag"] = True
                self.runtime.write_text(json.dumps(state), encoding="utf-8")
                captured = []
                def replace_then_fail(path, data):
                    candidate = json.loads(data)
                    unit = candidate["flow_units"][0]
                    if type(changed) is int:
                        unit["probe_flag"] = changed
                    else:
                        unit["goal"] = changed
                    raw = json.dumps(candidate, ensure_ascii=True).encode("ascii")
                    captured.append(raw)
                    atomic(path, raw)
                    raise OSError("write interrupted after replacement")
                with patch.object(paro, "_atomic_replace_bytes", side_effect=replace_then_fail):
                    result = self.step("a", "act")
                self.assertEqual(result.status, paro.STATUS_ERROR)
                self.assertIsNone(result.diagnostics["state_committed"])
                self.assertIsNone(result.diagnostics["new_cas_version"])
                self.assertEqual(result.diagnostics["candidate_cas_version"], 1)
                self.assertEqual(result.diagnostics["write_error"], "OSError: write interrupted after replacement")
                self.assertEqual(result.diagnostics["events"], [])
                self.assertEqual((self.runtime.read_bytes(), self.log.read_bytes()), (captured[0], journal))

    def test_escape_in_same_id_log_is_provably_inconsistent(self):
        import loop_event_log
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        append = loop_event_log.append_event
        for changed in (chr(0xd83d), chr(0xde00), 1):
            with self.subTest(changed=ascii(changed)):
                self.runtime.write_bytes(original)
                self.log.write_bytes(journal)
                lines = []
                def append_then_fail(row, *, log_path):
                    if row["event_type"] != "phase_transition":
                        return append(row, log_path=log_path)
                    altered = dict(row)
                    altered["payload"] = dict(row["payload"], reason={changed: changed} if isinstance(changed, str) else 1)
                    raw = json.dumps(altered, ensure_ascii=True).encode("ascii") + b"\n"
                    with log_path.open("ab") as stream:
                        stream.write(raw)
                    lines.append(raw)
                    raise OSError("write interrupted after append")
                with patch.object(loop_event_log, "append_event", side_effect=append_then_fail):
                    result = self.step("a", "act", event={"reason": True})
                self.assertTrue(result.success, result.reason)
                self.assertIs(result.diagnostics["state_committed"], True)
                self.assertEqual(result.new_cas_version, 1)
                first, second = result.diagnostics["events"]
                self.assertEqual((first["status"], second["status"]), ("confirmed", "inconsistent"))
                self.assertEqual(second["error"], "OSError: write interrupted after append")
                self.assertEqual(second["event_id"], json.loads(lines[0])["event_id"])
                self.assertTrue(self.log.read_bytes().endswith(lines[0]))
                self.assertEqual(len(self.events()), len(journal.splitlines()) + 2)

    def test_source_changed_to_escaped_text_reports_conflict(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        def interleave(candidate, event):
            state = json.loads(original)
            state["flow_units"][0]["goal"] = chr(0xd83d)
            self.runtime.write_bytes(json.dumps(state, ensure_ascii=True).encode("ascii"))
            return candidate
        result = self.step("a", "act", side_effects=interleave)
        self.assertEqual(result.status, paro.STATUS_CONFLICT)
        self.assertEqual(self.log.read_bytes(), journal)
        self.assertEqual(json.loads(self.runtime.read_bytes())["flow_units"][0]["goal"], chr(0xd83d))

    def test_raw_occupants_and_parent_chain(self):
        import loop_admission
        def unit(uid, version, tier="inner", parent=None, status="active"):
            u = _valid_unit(uid, runtime_status=status, loop_state=_active_loop_state(cas_version=version, tier=tier))
            u["parent_unit_id"] = parent
            return u
        snapshot = _valid_payload([unit("grand", 2), unit("parent", 1, parent="grand"),
                                   unit("kid", 1, parent="parent"), unit("sibling", 1, parent="parent"),
                                   unit("free", 0), unit("finished", 7, status="completed"),
                                   unit("other", 2, tier="middle")])
        # FIX-708 R7: the class setUp moved the runtime to .governance/ so a
        # project cap can be read; write this fixture beside it so every
        # adapter call below measures the same snapshot.
        _write_payload(self.runtime.parent, snapshot)
        adapter = loop_admission.check_wip_budget
        self.assertEqual(adapter("inner", runtime_file=self.runtime).occupants, ["grand", "kid", "parent", "sibling"])
        self.assertEqual(adapter("inner", runtime_file=self.runtime, unit_id="kid").occupants, ["kid", "sibling"])
        self.assertEqual(adapter("inner", runtime_file=self.runtime, unit_id="kid", count_self=True).occupants, ["sibling"])
        log = self.root / "budget.jsonl"
        result = adapter("inner", runtime_file=self.runtime, enclosing_unit="parent",
                         unit_id="new", log_path=log, budgets={"inner": 0})
        self.assertFalse(result.admitted)
        self.assertEqual(result.occupants, ["kid", "sibling"])
        self.assertEqual(json.loads(log.read_bytes())["event_id"], result.event["event_id"])

    def test_advisory_unknown_count_cannot_authorize_engine_write(self):
        import loop_admission
        journal = self.log.read_bytes()
        for name, raw, advisory in (("missing", None, True), ("invalid json", b"{broken", True),
                                    ("foreign origin", b'{"origin":"other","flow_units":[]}', False)):
            with self.subTest(name=name):
                if raw is None:
                    self.runtime.unlink()
                else:
                    self.runtime.write_bytes(raw)
                result = loop_admission.check_wip_budget("outer", runtime_file=self.runtime)
                self.assertIs(result.admitted, advisory)
                self.assertIsNone(result.active_count)
                self.assertTrue(result.reason)
                self.assertFalse(self.step("a", "act").success)
                self.assertEqual(self.runtime.read_bytes() if self.runtime.exists() else None, raw)
                self.assertEqual(self.log.read_bytes(), journal)

    def test_irregular_or_changed_runtime_never_grants_first_work(self):
        original = self.runtime.read_bytes()
        journal = self.log.read_bytes()
        for name in ("missing candidate CAS", "sibling bad CAS", "origin changed", "phase changed"):
            with self.subTest(name=name):
                state = json.loads(original)
                if name in ("origin changed", "phase changed"):
                    self.runtime.write_bytes(original)
                    if name.startswith("origin"):
                        state["origin"] = "foreign"
                    else:
                        state["flow_units"][0]["loop_state"]["agent_phase"] = "observe"
                    def change_after_read(unit, event):
                        self.runtime.write_text(json.dumps(state), encoding="utf-8")
                        return unit
                    result = self.step("a", "act", side_effects=change_after_read)
                else:
                    target = state["flow_units"][0 if name.startswith("missing") else 1]["loop_state"]
                    target.pop("cas_version")
                    self.runtime.write_text(json.dumps(state), encoding="utf-8")
                    result = self.step("a", "act")
                self.assertFalse(result.success, result)
                self.assertEqual(json.loads(self.runtime.read_bytes()), state)
                self.assertEqual(self.log.read_bytes(), journal)

    def test_write_failure_confirms_old_new_or_unknown_state(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        atomic = paro._atomic_replace_bytes
        for mode, committed in (("before", False), ("after", True), ("unknown", None)):
            with self.subTest(mode=mode):
                self.runtime.write_bytes(original)
                self.log.write_bytes(journal)
                def interrupt(path, data):
                    if mode == "after":
                        atomic(path, data)
                    elif mode == "unknown":
                        path.write_bytes(b"unreadable")
                    raise OSError("injected replace failure")
                with patch.object(paro, "_atomic_replace_bytes", side_effect=interrupt):
                    result = self.step("a", "act")
                self.assertIs(result.diagnostics["state_committed"], committed)
                self.assertEqual(result.success, committed is True)
                if committed is True:
                    self.assertEqual(result.new_cas_version, 1)
                    self.assertEqual([e["event_type"] for e in self.events()][-2:], ["wip_admit", "phase_transition"])
                else:
                    self.assertEqual(self.log.read_bytes(), journal)
                    self.assertEqual(self.runtime.read_bytes(), original if committed is False else b"unreadable")

    def test_disabled_and_callback_sinks_and_independent_event_failures(self):
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        for failed in ({"wip_admit"}, {"phase_transition"}, {"wip_admit", "phase_transition"}, set()):
            with self.subTest(failed=failed):
                self.runtime.write_bytes(original)
                calls = []
                def sink(event):
                    calls.append(event)
                    if event["event_type"] in failed:
                        raise OSError("audit unavailable")
                result = self.step("a", "act", event_log=sink)
                self.assertTrue(result.success)
                self.assertEqual([e["event_type"] for e in calls], ["wip_admit", "phase_transition"])
                if failed:
                    self.assertIs(result.diagnostics["state_committed"], True)
                    self.assertEqual(result.diagnostics["new_cas_version"], 1)
                    for receipt, event in zip(result.diagnostics["events"], calls, strict=True):
                        expected = "unconfirmed" if receipt["event_type"] in failed else "confirmed"
                        self.assertEqual((receipt["status"], receipt["event_id"]), (expected, event["event_id"]))
                else:
                    self.assertIsNone(result.diagnostics)
                self.assertEqual(self.log.read_bytes(), journal)
        self.runtime.write_bytes(original)
        # FIX-708 R7 (design §7 L2, DEC-639/P11): the default line no longer
        # denies, so the denial-event failure branch uses a project cap.
        (self.runtime.parent / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"outer": 1}, "history": []}), encoding="utf-8")
        self.assertTrue(self.step("a", "act", event_log=None).success)
        self.assertEqual(self.log.read_bytes(), journal)
        before_deny = self.runtime.read_bytes()
        def bad_sink(row):
            self.assertEqual(row["event_type"], "wip_deny")
            raise OSError("denial log unavailable")
        denied = self.step("b", "act", event_log=bad_sink)
        self.assertFalse(denied.success)
        self.assertIs(denied.diagnostics["state_committed"], False)
        self.assertEqual([r["status"] for r in denied.diagnostics["events"]], ["unconfirmed"])
        self.assertEqual(self.runtime.read_bytes(), before_deny)
        self.assertEqual(self.log.read_bytes(), journal)

    def test_file_sink_ambiguous_write_checks_identity_and_content(self):
        import loop_event_log
        append = loop_event_log.append_event
        original, journal = self.runtime.read_bytes(), self.log.read_bytes()
        for mode, expected in (("same", "confirmed"), ("different", "inconsistent")):
            with self.subTest(mode=mode):
                self.runtime.write_bytes(original)
                self.log.write_bytes(journal)
                def write_then_fail(event, *, log_path):
                    if event["event_type"] == "wip_admit":
                        row = event if mode == "same" else dict(event, actor="another actor")
                        append(row, log_path=log_path)
                        raise OSError("fsync result unavailable")
                    append(event, log_path=log_path)
                with patch.object(loop_event_log, "append_event", side_effect=write_then_fail):
                    result = self.step("a", "act", event_log=True)
                self.assertTrue(result.success)
                receipt, phase = result.diagnostics["events"]
                self.assertEqual((receipt["status"], phase["status"]), (expected, "confirmed"))
                self.assertEqual(sum(row["event_id"] == receipt["event_id"] for row in self.events()), 1)
                self.assertFalse(self.step("a", "act").success)


class PureValidatorLegalTransitionsTests(unittest.TestCase):
    """validate_transition accepts all 6 forward + 3 terminal transitions."""

    def test_entry_to_plan_activation(self):
        legal, reason = paro.validate_transition(None, "plan", {})
        self.assertTrue(legal, reason)
        self.assertEqual(reason, "phase_enter")

    def test_entry_aliases_accepted(self):
        for src in ("(entry)", "entry", ""):
            legal, _ = paro.validate_transition(src, "plan", {})
            self.assertTrue(legal, "entry alias {0!r} should activate".format(src))

    def test_plan_to_act(self):
        legal, reason = paro.validate_transition("plan", "act", {"reason": "accepted"})
        self.assertTrue(legal)
        self.assertEqual(reason, "phase_transition")

    def test_act_to_observe(self):
        legal, reason = paro.validate_transition("act", "observe", {})
        self.assertTrue(legal)
        self.assertEqual(reason, "phase_transition")

    def test_observe_to_reflect(self):
        legal, reason = paro.validate_transition("observe", "reflect",
                                                 {"gate_result": "NEEDS_CHANGE"})
        self.assertTrue(legal)
        self.assertIn("gate_result", reason)

    def test_reflect_to_plan_iterate_under_fuse(self):
        # loop_count (2) <= max_rounds (3) → iterate legal.
        legal, reason = paro.validate_transition(
            "reflect", "plan",
            {"gate_result": "NEEDS_CHANGE", "loop_count": 2, "max_rounds": 3},
        )
        self.assertTrue(legal)
        self.assertIn("back_edge", reason)

    def test_reflect_to_plan_iterate_at_max_is_still_legal(self):
        # §3.3 rule 2: round == max is STILL iterate (matching fuse_decision).
        legal, _ = paro.validate_transition(
            "reflect", "plan",
            {"gate_result": "NEEDS_CHANGE", "loop_count": 3, "max_rounds": 3},
        )
        self.assertTrue(legal, "loop_count == max_rounds must still iterate")

    def test_reflect_to_exit_gate_passed(self):
        legal, reason = paro.validate_transition(
            "reflect", "exit", {"gate_result": "APPROVED"},
        )
        self.assertTrue(legal)
        self.assertIn("loop_exit", reason)

    def test_reflect_to_escalate_fuse_trip(self):
        """FIX-690 keeps the fuse-terminal validation; no F-02 sheet is built.

        The pure validator returns the transition only. The escalation payload
        builder was deleted with the fuse question sheet; recovery is a
        registered path switch plus ``loop resume``.
        """
        # loop_count (6) > max_rounds (5) → escalate.
        legal, reason = paro.validate_transition(
            "reflect", "escalate",
            {"gate_result": "NEEDS_CHANGE", "loop_count": 6, "max_rounds": 5},
        )
        self.assertTrue(legal)
        self.assertIn("fuse_trip", reason)

    def test_any_phase_to_withdrawn(self):
        for frm in ("plan", "act", "observe", "reflect"):
            legal, reason = paro.validate_transition(frm, "withdrawn", {})
            self.assertTrue(legal, "{0}→withdrawn should be legal".format(frm))
            self.assertEqual(reason, "unit_withdrawn")


class PureValidatorIllegalTransitionsTests(unittest.TestCase):
    """validate_transition rejects all illegal transitions (fail-closed)."""

    def test_plan_to_observe_skips_act(self):
        legal, reason = paro.validate_transition("plan", "observe", {})
        self.assertFalse(legal)
        self.assertIn("skip", reason.lower() + reason)  # message mentions the jump

    def test_act_to_plan_reverse(self):
        legal, reason = paro.validate_transition("act", "plan", {})
        self.assertFalse(legal)

    def test_observe_to_act_reverse(self):
        legal, _ = paro.validate_transition("observe", "act", {})
        self.assertFalse(legal)

    def test_reflect_to_observe_reverse(self):
        legal, _ = paro.validate_transition("reflect", "observe", {})
        self.assertFalse(legal)

    def test_plan_to_reflect_big_skip(self):
        legal, _ = paro.validate_transition("plan", "reflect", {})
        self.assertFalse(legal)

    def test_same_phase_noop(self):
        legal, _ = paro.validate_transition("act", "act", {})
        self.assertFalse(legal)

    def test_entry_to_non_plan_rejected(self):
        legal, _ = paro.validate_transition(None, "act", {})
        self.assertFalse(legal)

    def test_reflect_to_exit_requires_passed_gate(self):
        # A failed gate result cannot drive reflect→exit.
        legal, reason = paro.validate_transition(
            "reflect", "exit", {"gate_result": "NEEDS_CHANGE"},
        )
        self.assertFalse(legal)
        self.assertIn("PASSED", reason)

    def test_reflect_to_plan_rejects_when_fuse_exhausted(self):
        # loop_count (6) > max_rounds (5): iterate is illegal; must escalate.
        legal, reason = paro.validate_transition(
            "reflect", "plan",
            {"gate_result": "NEEDS_CHANGE", "loop_count": 6, "max_rounds": 5},
        )
        self.assertFalse(legal)
        self.assertIn("fuse", reason.lower())

    def test_reflect_to_escalate_rejects_when_fuse_not_exhausted(self):
        legal, _ = paro.validate_transition(
            "reflect", "escalate",
            {"gate_result": "NEEDS_CHANGE", "loop_count": 1, "max_rounds": 5},
        )
        self.assertFalse(legal)

    def test_reflect_iterate_rejects_passed_gate(self):
        # A passed gate cannot drive iterate (use exit).
        legal, _ = paro.validate_transition(
            "reflect", "plan",
            {"gate_result": "APPROVED", "loop_count": 1, "max_rounds": 5},
        )
        self.assertFalse(legal)

    def test_reflect_iterate_requires_fuse_facts(self):
        # Missing loop_count/max_rounds → fail-closed rejection.
        legal, reason = paro.validate_transition(
            "reflect", "plan", {"gate_result": "NEEDS_CHANGE"},
        )
        self.assertFalse(legal)
        self.assertIn("loop_count", reason)

    def test_unknown_from_phase(self):
        legal, _ = paro.validate_transition("garbage", "act", {})
        self.assertFalse(legal)

    def test_unknown_to_phase(self):
        legal, _ = paro.validate_transition("plan", "garbage", {})
        self.assertFalse(legal)


# ═══════════════════════════════════════════════════════════════════════════
# 2. apply_transition: end-to-end legal transitions with side effects
# ═══════════════════════════════════════════════════════════════════════════


class ApplyTransitionSideEffectsTests(unittest.TestCase):
    """Each legal transition commits and produces the correct §3.2 side effects."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        self.runtime_path = _write_payload(self.tmpdir, _activated_payload())
        self.unit_id = "shitu.story.Skeleton"

    def _unit_on_disk(self):
        payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
        for u in payload["flow_units"]:
            if u["flow_unit_id"] == self.unit_id:
                return u
        raise AssertionError("unit not on disk")

    def test_plan_to_act_advances_phase_and_bumps_cas(self):
        r = paro.apply_transition(self.unit_id, "act", {"reason": "plan accepted"},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success, r.reason)
        self.assertEqual(r.event_type, "phase_transition")
        self.assertEqual(r.from_cas_version, 0)
        self.assertEqual(r.new_cas_version, 1)
        u = self._unit_on_disk()
        self.assertEqual(u["loop_state"]["agent_phase"], "act")
        self.assertEqual(u["loop_state"]["cas_version"], 1)

    def test_full_forward_chain_plan_act_observe_reflect(self):
        prev_cas = 0
        for to_phase, event in [
            ("act", {"reason": "accepted"}),
            ("observe", {"reason": "done"}),
            ("reflect", {"gate_result": "NEEDS_CHANGE", "reason": "review"}),
        ]:
            r = paro.apply_transition(self.unit_id, to_phase, event,
                                      runtime_file=self.runtime_path)
            self.assertTrue(r.success, "{0}: {1}".format(to_phase, r.reason))
            self.assertEqual(r.new_cas_version, prev_cas + 1)
            prev_cas = r.new_cas_version
        u = self._unit_on_disk()
        self.assertEqual(u["loop_state"]["agent_phase"], "reflect")
        self.assertEqual(u["loop_state"]["cas_version"], 3)

    def test_back_edge_increments_loop_count(self):
        # Drive to reflect with loop_count=0.
        for to_phase in ("act", "observe"):
            self.assertTrue(paro.apply_transition(
                self.unit_id, to_phase, {}, runtime_file=self.runtime_path).success)
        r = paro.apply_transition(self.unit_id, "reflect",
                                  {"gate_result": "NEEDS_CHANGE"},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success)
        # Now reflect→plan (iterate): loop_count 0→1.
        r2 = paro.apply_transition(self.unit_id, "plan",
                                   {"gate_result": "NEEDS_CHANGE"},
                                   runtime_file=self.runtime_path)
        self.assertTrue(r2.success, r2.reason)
        self.assertEqual(r2.event_type, "back_edge+gate_result")
        u = self._unit_on_disk()
        self.assertEqual(u["loop_state"]["agent_phase"], "plan")
        self.assertEqual(u["loop_state"]["loop_count"], 1)

    def test_exit_terminal_sets_gate_passed(self):
        for to_phase in ("act", "observe", "reflect"):
            paro.apply_transition(self.unit_id, to_phase,
                                  {"gate_result": "NEEDS_CHANGE"},
                                  runtime_file=self.runtime_path)
        r = paro.apply_transition(self.unit_id, "exit",
                                  {"gate_result": "APPROVED"},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success, r.reason)
        u = self._unit_on_disk()
        self.assertEqual(u["gate_state"]["status"], "passed")

    def test_escalate_terminal_trips_fuse_and_blocks(self):
        """FIX-690 keeps the ESCALATE terminal: fuse tripped and unit blocked.

        The terminal no longer carries an escalation question sheet; recovery
        is a registered path switch plus ``loop resume``.
        """
        # Set up a unit already at loop_count == max_rounds so escalate is legal.
        unit = _valid_unit(
            unit_id=self.unit_id, runtime_status="active",
            loop_state=_active_loop_state(
                agent_phase="reflect", loop_count=_TEST_MAX_ROUNDS + 1,
                cas_version=2, last_gate_result="NEEDS_CHANGE",
                tier="inner", max_rounds=_TEST_MAX_ROUNDS),
            gate_state=_valid_gate_state(status="failed", last_result="NEEDS_CHANGE"),
        )
        self.runtime_path = _write_payload(self.tmpdir, _valid_payload(units=[unit]))
        r = paro.apply_transition(self.unit_id, "escalate",
                                  {"gate_result": "NEEDS_CHANGE"},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success, r.reason)
        self.assertEqual(r.event_type, "fuse_trip+gate_result")
        u = self._unit_on_disk()
        self.assertTrue(u["loop_state"]["fuse"]["tripped"])
        self.assertEqual(u["runtime_status"], "blocked")
        self.assertEqual(u["gate_state"]["status"], "blocked")

    def test_withdraw_sets_runtime_status_withdrawn(self):
        r = paro.apply_transition(self.unit_id, "withdrawn", {},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success, r.reason)
        u = self._unit_on_disk()
        self.assertEqual(u["runtime_status"], "withdrawn")
        self.assertEqual(u["gate_state"]["status"], "withdrawn")


# ═══════════════════════════════════════════════════════════════════════════
# 3. Illegal transitions via apply_transition (no state mutation)
# ═══════════════════════════════════════════════════════════════════════════


class ApplyTransitionIllegalTests(unittest.TestCase):
    """Illegal transitions return STATUS_ILLEGAL and write nothing."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        self.runtime_path = _write_payload(self.tmpdir, _activated_payload())
        self.unit_id = "shitu.story.Skeleton"

    def _cas_on_disk(self):
        u = None
        payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
        for x in payload["flow_units"]:
            if x["flow_unit_id"] == self.unit_id:
                u = x
        return u["loop_state"]["cas_version"]

    def test_skip_act_rejected_no_mutation(self):
        before = self._cas_on_disk()
        r = paro.apply_transition(self.unit_id, "observe", {},
                                  runtime_file=self.runtime_path)
        self.assertEqual(r.status, paro.STATUS_ILLEGAL)
        self.assertEqual(self._cas_on_disk(), before, "illegal transition must not bump cas")

    def test_reverse_act_to_plan_rejected(self):
        paro.apply_transition(self.unit_id, "act", {}, runtime_file=self.runtime_path)
        before = self._cas_on_disk()
        r = paro.apply_transition(self.unit_id, "plan", {}, runtime_file=self.runtime_path)
        self.assertEqual(r.status, paro.STATUS_ILLEGAL)
        self.assertEqual(self._cas_on_disk(), before)

    def test_not_activated_unit_rejected(self):
        # A dormant unit (no cas_version) cannot transition via apply_transition.
        dormant = _valid_payload(units=[_valid_unit(runtime_status="dormant")])
        path = _write_payload(self.tmpdir, dormant)
        r = paro.apply_transition("shitu.story.Skeleton", "act", {}, runtime_file=path)
        self.assertEqual(r.status, paro.STATUS_ILLEGAL)
        self.assertIn("activate_unit", r.reason)

    def test_missing_unit_rejected_as_error(self):
        r = paro.apply_transition("no.such.unit", "act", {}, runtime_file=self.runtime_path)
        self.assertEqual(r.status, paro.STATUS_ERROR)


# ═══════════════════════════════════════════════════════════════════════════
# 4. CAS conflict + atomicity + monotonicity
# ═══════════════════════════════════════════════════════════════════════════


class CASConflictTests(unittest.TestCase):
    """Two concurrent writes to the same unit → second fails with CONFLICT."""

    def test_concurrent_write_to_same_unit_yields_conflict(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"

        # Simulate the §3.3 race precisely: another writer advanced this unit's
        # cas_version on disk (here, by one transition) BETWEEN our conceptual
        # read and write. We isolate the CAS check by bumping ONLY cas_version
        # on disk (leaving agent_phase at "plan") so the proposed plan→act
        # transition is still LEGAL — the only thing that can stop it is the CAS
        # version mismatch. This is exactly the §3.3.4 re-read check.
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        for u in payload["flow_units"]:
            if u["flow_unit_id"] == unit_id:
                u["loop_state"]["cas_version"] = 1  # simulate another commit
        runtime_path.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )

        # Now apply_transition reads cas=1, computes a plan→act that would
        # commit at cas=2, but the on-disk file is still cas=1 from the writer's
        # READ perspective at the start of the call. To force the conflict we
        # bump the on-disk version AGAIN inside the call's window by using a
        # side_effects hook that mutates the on-disk cas_version before the
        # commit. This deterministically reproduces "another writer committed
        # between our read and write".
        def rival_writer(new_unit, event):
            # Simulate a rival committing during our compute window.
            rival_payload = json.loads(runtime_path.read_text(encoding="utf-8"))
            for ru in rival_payload["flow_units"]:
                if ru["flow_unit_id"] == unit_id:
                    ru["loop_state"]["cas_version"] = (
                        ru["loop_state"].get("cas_version", 1) + 1
                    )
            runtime_path.write_text(
                json.dumps(rival_payload, ensure_ascii=False, sort_keys=True, indent=2),
                encoding="utf-8",
            )
            return new_unit

        r = paro.apply_transition(unit_id, "act", {"reason": "B"},
                                  runtime_file=runtime_path,
                                  side_effects=rival_writer)
        self.assertEqual(r.status, paro.STATUS_CONFLICT, r.reason)
        self.assertIn("CAS conflict", r.reason)
        self.assertIn("cas_version", r.reason)

    def test_conflict_then_retry_succeeds_at_higher_version(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"

        # First writer commits plan→act.
        paro.apply_transition(unit_id, "act", {}, runtime_file=runtime_path)
        # A retried transition with max_retries re-reads fresh state and commits.
        r = paro.apply_transition(unit_id, "observe", {},
                                  runtime_file=runtime_path, max_retries=2)
        self.assertTrue(r.success, r.reason)
        self.assertEqual(r.new_cas_version, 2)


class CASAtomicityTests(unittest.TestCase):
    """The file is either old or new, never partial/torn."""

    def test_write_produces_valid_json_either_old_or_new(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"

        # Capture the pre-write bytes.
        before = runtime_path.read_bytes()
        # Apply a transition.
        paro.apply_transition(unit_id, "act", {}, runtime_file=runtime_path)
        after = runtime_path.read_bytes()

        # Both snapshots must be valid JSON (atomic replace → no torn state).
        json.loads(before.decode("utf-8"))
        json.loads(after.decode("utf-8"))
        # And the two must differ (the transition committed).
        self.assertNotEqual(before, after)

    def test_no_tmp_file_left_behind(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"
        paro.apply_transition(unit_id, "act", {}, runtime_file=runtime_path)
        leftovers = [p for p in Path(tmpdir).iterdir() if p.suffix == ".tmp"]
        self.assertEqual(leftovers, [], "no .tmp file should remain after atomic commit")


class CASMonotonicityTests(unittest.TestCase):
    """Each transition increments cas_version by exactly 1."""

    def test_monotonic_increment_across_chain(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"
        expected = 0
        for to_phase, event in [
            ("act", {}),
            ("observe", {}),
            ("reflect", {"gate_result": "NEEDS_CHANGE"}),
            ("plan", {"gate_result": "NEEDS_CHANGE"}),  # back-edge
        ]:
            r = paro.apply_transition(unit_id, to_phase, event, runtime_file=runtime_path)
            self.assertTrue(r.success, "{0}: {1}".format(to_phase, r.reason))
            expected += 1
            self.assertEqual(r.new_cas_version, expected)
            self.assertEqual(r.new_cas_version, r.from_cas_version + 1)


# ═══════════════════════════════════════════════════════════════════════════
# 5. Activation (entry→plan)
# ═══════════════════════════════════════════════════════════════════════════


class ActivationTests(unittest.TestCase):
    """activate_unit performs the (entry)→plan transition (cas_version=0)."""

    def test_activation_sets_initial_state(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        # Start from a dormant unit (as migration writes them).
        dormant = _valid_payload(units=[_valid_unit(runtime_status="dormant")])
        runtime_path = _write_payload(tmpdir, dormant)
        unit_id = "shitu.story.Skeleton"

        r = paro.activate_unit(unit_id, runtime_file=runtime_path,
                               tier="inner", fuse_max_rounds=5)
        self.assertTrue(r.success, r.reason)
        self.assertEqual(r.new_cas_version, 0)
        self.assertEqual(r.event_type, "phase_enter")

        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        u = [x for x in payload["flow_units"] if x["flow_unit_id"] == unit_id][0]
        ls = u["loop_state"]
        self.assertEqual(ls["agent_phase"], "plan")
        self.assertEqual(ls["loop_count"], 0)
        self.assertEqual(ls["cas_version"], 0)
        self.assertFalse(ls["fuse"]["tripped"])
        self.assertEqual(ls["fuse"]["max_rounds"], 5)
        self.assertEqual(ls["active_loop_tier"], "inner")
        self.assertTrue(ls["active_loop"])
        self.assertEqual(u["runtime_status"], "active")

    def test_double_activation_is_conflict(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())  # already cas=0
        unit_id = "shitu.story.Skeleton"
        r = paro.activate_unit(unit_id, runtime_file=runtime_path,
                               tier="inner", fuse_max_rounds=5)
        self.assertEqual(r.status, paro.STATUS_CONFLICT)
        self.assertIn("already activated", r.reason)


# ═══════════════════════════════════════════════════════════════════════════
# 6. Restart recovery
# ═══════════════════════════════════════════════════════════════════════════


class RecoveryTests(unittest.TestCase):
    """recover_state re-reads the state file (read-based, not replay-based)."""

    def test_recovery_without_event_log_trusts_state_file(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"
        # Drive the unit forward to a known state.
        for to_phase, ev in [("act", {}), ("observe", {}),
                             ("reflect", {"gate_result": "NEEDS_CHANGE"})]:
            paro.apply_transition(unit_id, to_phase, ev, runtime_file=runtime_path)

        # "Restart" — call recover_state (no event log).
        result = paro.recover_state(runtime_path)
        self.assertTrue(result.runtime_found)
        self.assertEqual(result.conflicts, [])
        state = result.units[unit_id]
        self.assertEqual(state["agent_phase"], "reflect")
        self.assertEqual(state["cas_version"], 3)
        self.assertEqual(state["loop_count"], 0)
        self.assertFalse(state["fuse_tripped"])

    def test_recovery_missing_file_returns_not_found(self):
        result = paro.recover_state(Path(tempfile.mkdtemp(prefix="paro_test_")) / "nope.json")
        self.assertFalse(result.runtime_found)
        self.assertEqual(result.units, {})

    def test_recovery_state_ahead_of_log_synthesizes_event(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"
        paro.apply_transition(unit_id, "act", {}, runtime_file=runtime_path)  # cas 0→1

        # Event log is BEHIND the state file (last event cas=0; on-disk cas=1).
        event_log = [
            {"unit_id": unit_id, "event_type": "phase_enter", "to_phase": "plan",
             "cas_version": 0},
        ]
        result = paro.recover_state(runtime_path, event_log=event_log)
        self.assertEqual(result.conflicts, [])
        # A synthetic phase_recovery event should be recorded for FEAT-007.
        synth = [e for e in result.synthetic_events if e["unit_id"] == unit_id]
        self.assertTrue(synth, "state-ahead-of-log should synthesize a recovery event")

    def test_recovery_log_ahead_of_state_fail_closes_unit(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())  # on-disk cas=0
        unit_id = "shitu.story.Skeleton"

        # Event log is AHEAD of the state file (last event cas=2; on-disk cas=0).
        # This is the DANGEROUS case — the unit must be fail-closed to blocked.
        event_log = [
            {"unit_id": unit_id, "event_type": "phase_enter", "to_phase": "plan",
             "cas_version": 0},
            {"unit_id": unit_id, "event_type": "phase_transition", "from_phase": "plan",
             "to_phase": "act", "cas_version": 1},
            {"unit_id": unit_id, "event_type": "phase_transition", "from_phase": "act",
             "to_phase": "observe", "cas_version": 2},
        ]
        result = paro.recover_state(runtime_path, event_log=event_log)
        self.assertIn(unit_id, result.conflicts)
        self.assertEqual(result.units[unit_id]["runtime_status"], "blocked")
        self.assertEqual(result.units[unit_id]["recovery_status"], paro.RECOVERY_CONFLICT)


# ═══════════════════════════════════════════════════════════════════════════
# 7. Unification invariant preserved across transitions
# ═══════════════════════════════════════════════════════════════════════════


class UnificationInvariantTests(unittest.TestCase):
    """Every transition keeps loop_state.last_gate_result == gate_state.last_result."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        self.runtime_path = _write_payload(self.tmpdir, _activated_payload())
        self.unit_id = "shitu.story.Skeleton"

    def _unit(self):
        payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
        return [x for x in payload["flow_units"] if x["flow_unit_id"] == self.unit_id][0]

    def test_unification_holds_after_gate_bearing_transitions(self):
        for to_phase, ev in [("act", {}), ("observe", {}),
                             ("reflect", {"gate_result": "NEEDS_CHANGE"}),
                             ("plan", {"gate_result": "NEEDS_CHANGE"})]:
            r = paro.apply_transition(self.unit_id, to_phase, ev,
                                      runtime_file=self.runtime_path)
            self.assertTrue(r.success, "{0}: {1}".format(to_phase, r.reason))
            u = self._unit()
            ls = u["loop_state"]
            gs = u["gate_state"]
            self.assertEqual(
                ls["last_gate_result"], gs["last_result"],
                "unification broken after {0}: ls={1!r} gs={2!r}".format(
                    to_phase, ls["last_gate_result"], gs["last_result"]),
            )

    def test_exit_and_escalate_keep_unification(self):
        # Drive to reflect, then exit (passed).
        for to_phase, ev in [("act", {}), ("observe", {}),
                             ("reflect", {"gate_result": "NEEDS_CHANGE"})]:
            paro.apply_transition(self.unit_id, to_phase, ev,
                                  runtime_file=self.runtime_path)
        # Reset to a fresh reflect unit for the escalate case.
        unit = _valid_unit(
            unit_id=self.unit_id, runtime_status="active",
            loop_state=_active_loop_state(
                agent_phase="reflect", loop_count=_TEST_MAX_ROUNDS + 1,
                cas_version=2, last_gate_result="NEEDS_CHANGE",
                tier="inner", max_rounds=_TEST_MAX_ROUNDS),
            gate_state=_valid_gate_state(status="failed", last_result="NEEDS_CHANGE"),
        )
        path = _write_payload(self.tmpdir, _valid_payload(units=[unit]))
        r = paro.apply_transition(self.unit_id, "escalate",
                                  {"gate_result": "NEEDS_CHANGE"}, runtime_file=path)
        self.assertTrue(r.success)
        payload = json.loads(path.read_text(encoding="utf-8"))
        u = [x for x in payload["flow_units"] if x["flow_unit_id"] == self.unit_id][0]
        self.assertEqual(u["loop_state"]["last_gate_result"], u["gate_state"]["last_result"])


# ═══════════════════════════════════════════════════════════════════════════
# 8. Validator extension (additive)
# ═══════════════════════════════════════════════════════════════════════════


class ValidatorExtensionTests(unittest.TestCase):
    """validate_loop_runtime_v2_with_transitions enforces cas_version rules."""

    def _failures(self, payload, event_log=None):
        return flow_unit_runtime_v2.validate_loop_runtime_v2_with_transitions(
            payload, event_log=event_log,
        )

    def test_valid_active_unit_with_cas_version_passes(self):
        self.assertEqual(self._failures(_activated_payload()), [])

    def test_active_unit_without_cas_version_fails(self):
        payload = _activated_payload()
        # Strip cas_version from the active unit.
        del payload["flow_units"][0]["loop_state"]["cas_version"]
        failures = self._failures(payload)
        self.assertTrue(any("cas_version" in f and "required" in f for f in failures),
                        "expected cas_version-required failure; got: {0}".format(failures))

    def test_dormant_unit_without_cas_version_passes(self):
        # Dormant units may omit cas_version (write-once at migration).
        payload = _valid_payload(units=[_valid_unit(runtime_status="dormant")])
        self.assertEqual(self._failures(payload), [],
                         "dormant unit without cas_version should pass FEAT-005 extension")

    def test_cas_version_as_bool_fails(self):
        payload = _activated_payload()
        payload["flow_units"][0]["loop_state"]["cas_version"] = True
        failures = self._failures(payload)
        self.assertTrue(any("non-negative integer" in f and "not bool" in f for f in failures),
                        "expected cas_version-not-bool failure; got: {0}".format(failures))

    def test_cas_version_negative_fails(self):
        payload = _activated_payload()
        payload["flow_units"][0]["loop_state"]["cas_version"] = -1
        failures = self._failures(payload)
        self.assertTrue(any("non-negative integer" in f for f in failures))

    def test_without_event_log_skips_consistency_check(self):
        # An event_log=None must NOT add any transition/monotonicity failures
        # even if a (hypothetical) log would be inconsistent.
        payload = _activated_payload()
        self.assertEqual(self._failures(payload, event_log=None), [])

    def test_event_log_monotonicity_violation_detected(self):
        payload = _activated_payload()
        unit_id = payload["flow_units"][0]["flow_unit_id"]
        # cas_version jumps 0 → 5 (skips 1,2,3,4): monotonicity violation.
        event_log = [
            {"unit_id": unit_id, "to_phase": "plan", "cas_version": 0},
            {"unit_id": unit_id, "from_phase": "plan", "to_phase": "act", "cas_version": 5},
        ]
        failures = self._failures(payload, event_log=event_log)
        self.assertTrue(any("monotonic" in f for f in failures),
                        "expected monotonicity failure; got: {0}".format(failures))

    def test_event_log_illegal_transition_detected(self):
        payload = _activated_payload()
        unit_id = payload["flow_units"][0]["flow_unit_id"]
        # plan → observe is an illegal skip in the event log.
        event_log = [
            {"unit_id": unit_id, "to_phase": "plan", "cas_version": 0},
            {"unit_id": unit_id, "from_phase": "plan", "to_phase": "observe",
             "cas_version": 1},
        ]
        failures = self._failures(payload, event_log=event_log)
        self.assertTrue(any("illegal phase transition" in f for f in failures),
                        "expected illegal-transition failure; got: {0}".format(failures))

    def test_event_log_legal_replay_passes(self):
        payload = _activated_payload()
        unit_id = payload["flow_units"][0]["flow_unit_id"]
        event_log = [
            {"unit_id": unit_id, "to_phase": "plan", "cas_version": 0},
            {"unit_id": unit_id, "from_phase": "plan", "to_phase": "act", "cas_version": 1},
            {"unit_id": unit_id, "from_phase": "act", "to_phase": "observe", "cas_version": 2},
            {"unit_id": unit_id, "from_phase": "observe", "to_phase": "reflect",
             "cas_version": 3, "gate_result": "NEEDS_CHANGE"},
            {"unit_id": unit_id, "from_phase": "reflect", "to_phase": "plan",
             "cas_version": 4, "gate_result": "NEEDS_CHANGE",
             "loop_count": 0, "max_rounds": _TEST_MAX_ROUNDS},
        ]
        failures = self._failures(payload, event_log=event_log)
        self.assertEqual(failures, [], "legal replay should pass; got: {0}".format(failures))

    def test_0670_validator_still_runs_as_base(self):
        """The additive function still surfaces 0.67.0 failures (e.g. bad enum)."""
        payload = _activated_payload()
        payload["schema_version"] = "1.0"  # 0.67.0 base rejects this.
        failures = self._failures(payload)
        self.assertTrue(any("schema_version must be 2.0" in f for f in failures))


# ═══════════════════════════════════════════════════════════════════════════
# 9. Threading test — CAS correctness (no lost updates) [LOAD-BEARING]
# ═══════════════════════════════════════════════════════════════════════════


class ThreadingCASTests(unittest.TestCase):
    """Verify CAS results against the version each writer actually read (ADR-014 §3.5)."""

    def _assert_snapshot_race(self, pool, runtime_path, reader_count):
        snapshots_read = threading.Barrier(reader_count, timeout=30)

        def after_read(unit, event):
            # apply_transition has validated plan/v0 but has not acquired the commit lock.
            snapshots_read.wait()
            return unit

        writers = [
            pool.submit(paro.apply_transition, "shitu.story.Skeleton", "act",
                        runtime_file=runtime_path, side_effects=after_read)
            for _ in range(reader_count)
        ]
        results = [writer.result(timeout=30) for writer in writers]
        outcomes = [(r.status, r.from_phase, r.from_cas_version, r.new_cas_version)
                    for r in results]
        self.assertCountEqual(
            outcomes,
            [(paro.STATUS_SUCCESS, "plan", 0, 1)]
            + [(paro.STATUS_CONFLICT, "plan", 0, None)] * (reader_count - 1),
            msg=[(r.status, r.reason) for r in results],
        )

        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        unit, = payload["flow_units"]
        self.assertEqual(unit["flow_unit_id"], "shitu.story.Skeleton")
        self.assertEqual(unit["loop_state"]["agent_phase"], "act")
        self.assertEqual(unit["loop_state"]["cas_version"], 1)

    def test_many_threads_one_success_rest_conflict(self):
        with tempfile.TemporaryDirectory(prefix="paro_thread_") as tmpdir:
            runtime_path = _write_payload(tmpdir, _activated_payload())
            with ThreadPoolExecutor(max_workers=12) as pool:
                self._assert_snapshot_race(pool, runtime_path, reader_count=12)

    def test_late_reader_sees_committed_phase(self):
        with tempfile.TemporaryDirectory(prefix="paro_thread_") as tmpdir:
            runtime_path = _write_payload(tmpdir, _activated_payload())
            allow_late_read = threading.Event()

            def read_after_commit():
                self.assertTrue(allow_late_read.wait(timeout=30), "timed out waiting for commit")
                return paro.apply_transition("shitu.story.Skeleton", "act", runtime_file=runtime_path)

            with ThreadPoolExecutor(max_workers=12) as pool:
                late_reader = pool.submit(read_after_commit)
                try:
                    self._assert_snapshot_race(pool, runtime_path, reader_count=11)
                    committed_bytes = runtime_path.read_bytes()
                finally:
                    allow_late_read.set()
                result = late_reader.result(timeout=30)

            self.assertEqual(result.status, paro.STATUS_ILLEGAL, result.reason)
            self.assertEqual((result.from_phase, result.from_cas_version), ("act", 1))
            self.assertIsNone(result.new_cas_version)
            self.assertEqual(runtime_path.read_bytes(), committed_bytes)

    def test_distinct_transitions_under_contention_commit_each_once(self):
        """A serial chain driven under thread contention commits each step exactly once.

        Three threads concurrently attempt to advance the unit through
        plan→act→observe→reflect. Because the CAS lock serializes the critical
        sections and each ``apply_transition`` re-reads fresh state, the chain
        advances monotonically — cas_versions 1, 2, 3 are each committed exactly
        once, with no lost update and no double-application. Workers whose
        assigned transition was already committed by a faster peer observe
        ILLEGAL (their source phase has moved past) and bail cleanly.

        This is the load-bearing no-lost-update proof for DISTINCT transitions:
        the final on-disk state is ``reflect`` at ``cas_version == 3`` and the
        set of committed cas_versions is exactly ``{1, 2, 3}``.
        """
        tmpdir = tempfile.mkdtemp(prefix="paro_thread_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"

        # Each worker tries ONE specific transition, retrying on CONFLICT and
        # on transient ILLEGAL (its source phase hasn't been reached yet). It
        # gives up cleanly once the unit's phase has advanced PAST its target
        # (a faster peer already committed that step).
        plan = [
            ("act", {}),
            ("observe", {}),
            ("reflect", {"gate_result": "NEEDS_CHANGE"}),
        ]
        committed_versions = []
        versions_lock = threading.Lock()
        start_barrier = threading.Barrier(len(plan))

        def worker(to_phase, ev):
            import time
            order = {"plan": 0, "act": 1, "observe": 2, "reflect": 3}
            target_rank = order.get(to_phase, -1)
            start_barrier.wait()
            for _ in range(400):
                r = paro.apply_transition(unit_id, to_phase, ev,
                                          runtime_file=runtime_path,
                                          max_retries=8)
                if r.success:
                    with versions_lock:
                        committed_versions.append(r.new_cas_version)
                    return
                # Re-read the current phase to decide whether our target has
                # been overshot by a faster peer (permanent — bail) or whether
                # the ILLEGAL/CONFLICT/ERROR is transient (retry). ERROR can
                # surface on Windows when a concurrent read/write collides on
                # a file handle; it is transient under our CAS lock.
                try:
                    payload = json.loads(runtime_path.read_text(encoding="utf-8"))
                    cur = None
                    for u in payload.get("flow_units", []):
                        if u.get("flow_unit_id") == unit_id:
                            ls = u.get("loop_state") or {}
                            cur = ls.get("agent_phase")
                except (json.JSONDecodeError, OSError):
                    cur = None
                if cur is not None and order.get(cur, -1) >= target_rank:
                    return  # our target phase already reached/overshot: done.
                time.sleep(0.001)

        threads = [
            threading.Thread(target=worker, args=(to_phase, ev))
            for to_phase, ev in plan
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        # The load-bearing assertions: each of the three cas_versions committed
        # exactly once (no lost update, no double-application), and the final
        # on-disk state is the terminal phase of the chain.
        self.assertEqual(
            sorted(committed_versions), [1, 2, 3],
            "committed cas_versions must be exactly [1,2,3]; got {0}".format(
                sorted(committed_versions)),
        )
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        u = [x for x in payload["flow_units"] if x["flow_unit_id"] == unit_id][0]
        self.assertEqual(u["loop_state"]["agent_phase"], "reflect")
        self.assertEqual(u["loop_state"]["cas_version"], 3)


# ═══════════════════════════════════════════════════════════════════════════
# 10. side_effects callback hook (the FEAT-006 extension point)
# ═══════════════════════════════════════════════════════════════════════════


class SideEffectsHookTests(unittest.TestCase):
    """The side_effects callable lets FEAT-006 augment the committed unit."""

    def test_side_effects_callback_applied_and_cas_still_bumped(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"

        def add_evidence(new_unit, event):
            new_unit["gate_state"]["evidence_refs"] = ["EV-001"]
            return new_unit

        r = paro.apply_transition(unit_id, "act", {"reason": "x"},
                                  runtime_file=runtime_path,
                                  side_effects=add_evidence)
        self.assertTrue(r.success)
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        u = [x for x in payload["flow_units"] if x["flow_unit_id"] == unit_id][0]
        self.assertEqual(u["gate_state"]["evidence_refs"], ["EV-001"])
        self.assertEqual(u["loop_state"]["cas_version"], 1)

    def test_side_effects_callback_raising_aborts_no_mutation(self):
        tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        runtime_path = _write_payload(tmpdir, _activated_payload())
        unit_id = "shitu.story.Skeleton"
        before = runtime_path.read_bytes()

        def boom(new_unit, event):
            raise RuntimeError("intentional")

        r = paro.apply_transition(unit_id, "act", {}, runtime_file=runtime_path,
                                  side_effects=boom)
        self.assertEqual(r.status, paro.STATUS_ERROR)
        self.assertIn("intentional", r.reason)
        # No mutation committed.
        self.assertEqual(runtime_path.read_bytes(), before)


# ═══════════════════════════════════════════════════════════════════════════
# 11. FIX-656 v6 commit-guard seam (the protected final-pass commit)
# ═══════════════════════════════════════════════════════════════════════════


def _cas_probe_free(runtime_path):
    """Non-blocking probe: True when nobody holds the .cas cross-process lock."""
    lock_path = Path(str(runtime_path.with_suffix(".cas")) + ".lock")
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            locked = True
            return True
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
        return True
    except OSError:
        return False
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


class _RecordingSession:
    """A guard session recording its own release for the seam assertions."""

    def __init__(self, journal):
        self.journal = journal
        self.closed = False
        self.cleanup_error = None
        journal["session"] = self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False

    def close(self):
        self.closed = True


class CommitGuardSeamTests(unittest.TestCase):
    """apply_transition's commit_guard: single entry, zero-write refusals (C2/C3)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="paro_test_")
        self.runtime_path = _write_payload(self.tmpdir, _activated_payload())
        self.unit_id = "shitu.story.Skeleton"

    def _guard_factory(self, journal, session=None, bind_raises=None):
        def factory(on_disk_unit):
            journal["bound_unit"] = on_disk_unit["flow_unit_id"]
            journal["bound_cas"] = on_disk_unit["loop_state"]["cas_version"]
            thread_lock = paro._file_lock(str(Path(self.runtime_path).resolve()))
            acquired = thread_lock.acquire(blocking=False)
            journal["thread_lock_held"] = not acquired
            if acquired:
                thread_lock.release()
            journal["cas_lock_held"] = not _cas_probe_free(self.runtime_path)
            if bind_raises is not None:
                raise bind_raises
            journal["entered"] = True
            return session if session is not None else _RecordingSession(journal)
        return factory

    def test_default_none_keeps_behavior_identical(self):
        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path)
        self.assertTrue(r.success, r.reason)
        self.assertIsNone(r.diagnostics)

    def test_guard_runs_inside_the_commit_critical_section(self):
        journal = {}
        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path,
                                  commit_guard=self._guard_factory(journal))
        self.assertTrue(r.success, r.reason)
        self.assertEqual(journal["bound_unit"], self.unit_id)
        self.assertEqual(journal["bound_cas"], 0)
        self.assertTrue(journal["thread_lock_held"], journal)
        self.assertTrue(journal["cas_lock_held"], journal)
        self.assertTrue(journal["session"].closed)

    def test_bind_refusal_is_a_zero_write_zero_event_illegal_result(self):
        from loop_alignment import GuardRefusal

        journal = {}
        before = self.runtime_path.read_bytes()
        events = []
        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path,
                                  commit_guard=self._guard_factory(journal, bind_raises=GuardRefusal(
                                      "candidate_mismatch", "the staged candidate drifted")),
                                  event_log=events.append)
        self.assertEqual(r.status, paro.STATUS_ILLEGAL, r.reason)
        self.assertIn("drifted", r.reason)
        self.assertEqual(self.runtime_path.read_bytes(), before)
        self.assertEqual(events, [])
        self.assertEqual(r.diagnostics["cause_key"], "candidate_mismatch")
        self.assertFalse(r.diagnostics["state_committed"])
        self.assertIsNone(r.diagnostics["new_cas_version"])
        self.assertEqual(r.diagnostics["events"], [])

    def test_event_sink_observes_the_session_already_released(self):
        journal = {}
        events = []

        def sink(ev):
            events.append(ev)
            if ev["event_type"] == "phase_transition":
                journal["closed_at_phase_event"] = journal["session"].closed

        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path,
                                  commit_guard=self._guard_factory(journal),
                                  event_log=sink)
        self.assertTrue(r.success, r.reason)
        self.assertTrue(journal["closed_at_phase_event"],
                        "the guard session must be released before events append")
        self.assertTrue(journal["session"].closed)
        self.assertIsNone(r.diagnostics)

    def test_cas_conflict_never_enters_the_guard(self):
        journal = {}
        runtime_path = self.runtime_path
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        for u in payload["flow_units"]:
            if u["flow_unit_id"] == self.unit_id:
                u["loop_state"]["cas_version"] = 1
        runtime_path.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")

        def rival_writer(new_unit, event):
            rival = json.loads(runtime_path.read_text(encoding="utf-8"))
            for ru in rival["flow_units"]:
                if ru["flow_unit_id"] == self.unit_id:
                    ru["loop_state"]["cas_version"] += 1
            runtime_path.write_text(
                json.dumps(rival, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
            return new_unit

        r = paro.apply_transition(self.unit_id, "act", {"reason": "B"},
                                  runtime_file=runtime_path,
                                  side_effects=rival_writer,
                                  commit_guard=self._guard_factory(journal))
        self.assertEqual(r.status, paro.STATUS_CONFLICT, r.reason)
        self.assertNotIn("entered", journal)
        self.assertNotIn("bound_unit", journal)

    def test_replace_oserror_releases_the_session_and_reports_state(self):
        journal = {}
        before = self.runtime_path.read_bytes()
        original = paro._atomic_replace_bytes

        def failing_replace(path, content):
            raise OSError("disk full")

        with patch.object(paro, "_atomic_replace_bytes", side_effect=failing_replace):
            r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                      runtime_file=self.runtime_path,
                                      commit_guard=self._guard_factory(journal))
        self.assertEqual(r.status, paro.STATUS_ERROR, r.reason)
        self.assertEqual(self.runtime_path.read_bytes(), before)
        self.assertTrue(journal["session"].closed, "the session must be released on the error path too")
        self.assertFalse(r.diagnostics["state_committed"])
        self.assertIn("disk full", r.diagnostics["write_error"])

    def test_cleanup_failure_surfaces_on_the_committed_result(self):
        class _BrokenCleanup(_RecordingSession):
            def close(self):
                super().close()
                self.cleanup_error = "index lock cleanup failed at <index>.lock"

        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path,
                                  commit_guard=self._guard_factory({}, session=_BrokenCleanup({})))
        self.assertTrue(r.success, r.reason)
        self.assertTrue(r.diagnostics["state_committed"])
        self.assertIn("cleanup failed", r.diagnostics["cleanup_warning"])

    def test_fix662_release_guard_session_structures_a_raising_close(self):
        class _RaisingClose:
            cleanup_error = None

            def close(self):
                raise PermissionError("unlink denied")

        cleanup = paro._release_guard_session(_RaisingClose())
        self.assertIsInstance(cleanup, list)
        self.assertTrue(any("release failed" in item for item in cleanup), cleanup)

        r = paro.apply_transition(self.unit_id, "act", {"reason": "x"},
                                  runtime_file=self.runtime_path,
                                  commit_guard=self._guard_factory({}, session=_RaisingClose()))
        self.assertTrue(r.success, r.reason)
        self.assertTrue(r.diagnostics["state_committed"])
        self.assertTrue(r.diagnostics["cleanup_errors"])
        self.assertIn("release failed", r.diagnostics["cleanup_warning"])

    def test_fix662_release_guard_session_accepts_tuple_cleanup_errors(self):
        class _TupleCleanup:
            cleanup_error = ("first cleanup failure", "second cleanup failure")

            def close(self):
                pass

        self.assertEqual(paro._release_guard_session(_TupleCleanup()),
                         ["first cleanup failure", "second cleanup failure"])

    def test_fix662_transition_diagnostics_does_not_duplicate_cleanup_errors(self):
        detail = paro._transition_diagnostics(
            "u", 0, True, [], cleanup_warning="first; second",
            cleanup_errors=["first", "second"])
        self.assertEqual(detail["cleanup_errors"], ["first", "second"])
        self.assertEqual(detail["cleanup_warning"], "first; second")




if __name__ == "__main__":
    unittest.main()
