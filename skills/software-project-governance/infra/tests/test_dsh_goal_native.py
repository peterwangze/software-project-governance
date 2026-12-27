"""The real DSH JSON leaf with separate processes and disposable projects."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_INFRA = Path(__file__).resolve().parent.parent
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

from delivery_acceptance import CONTRACT, RECEIPT, artifact_sha256  # noqa: E402
import dsh_goal_native as native_policy  # noqa: E402
from dsh_goal_native import MAX_REQUEST, PROFILE  # noqa: E402


class NativeGoalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.env = os.environ.copy()
        for switch in ("GOVERNANCE_GOAL_BRIDGE", "GOVERNANCE_GOAL_BRIDGE_DISABLED"):
            self.env.pop(switch, None)
        self.objective = "完成真实用户旅程。\n  保留原始空格。 "
        self.request = {"schema_version": 1, "action": "admit", "session_id": "native-session",
                        "goal_id": "native-goal-83", "revision": 1, "objective": self.objective,
                        "max_rounds": 10, "usage": {"rounds": 0}}
        self.budget = {"max_rounds": 10, "max_tokens": 1_000, "max_seconds": 60}
        self.template = {"release_version": "1.0", "artifact": "product.txt", "entrypoint": "/",
                         "producer": "builder", "verifier": "independent-qa",
                         "criteria": {"journey": "The user can complete the main journey"}}
        self.profile = {"schema_version": 1, "intent_sha256": self.sha(self.objective.encode("utf-8")),
                        "budget": self.budget, "contract": self.template}
        self.state_path = self.gov / "goal-bridge" / (self.request["goal_id"] + ".json")
        self.write_json(self.root / PROFILE, self.profile)

    @staticmethod
    def sha(payload):
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def write_json(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def subprocess(self, script, *args, input=None, exit_code=0):
        result = subprocess.run([sys.executable, str(_INFRA / script), *args], input=input,
                                capture_output=True, env=self.env, timeout=15)
        self.assertEqual(exit_code, result.returncode, result.stdout + result.stderr)
        self.assertEqual(b"", result.stderr)
        if input is not None:
            self.assertEqual(1, len(result.stdout.splitlines()))
            self.assertNotIn(self.objective.strip(), result.stdout.decode("utf-8"))
        return json.loads(result.stdout)

    def native(self, status, code, **updates):
        request = {**self.request, **updates}
        result = self.subprocess("dsh_goal_native.py", "--project-root", str(self.root),
                                 input=json.dumps(request).encode("utf-8"))
        self.assertEqual((status, code), (result["status"], result["code"]))
        for key in ("goal_id", "session_id", "revision"):
            self.assertEqual(request[key], result[key])
        return result

    def bridge(self, action, *args, exit_code=0):
        return self.subprocess("goal_bridge.py", "--project-root", str(self.root), "goal-bridge", "--goal",
                               self.request["goal_id"], "--action", action, *args, exit_code=exit_code)

    def state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def make_progress_visible(self):
        runtime_path = self.gov / "flow-unit-runtime.json"
        runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
        for unit in runtime["flow_units"]:
            if unit["flow_unit_id"] == self.request["goal_id"]:
                unit.setdefault("gate_history", []).append({
                    "gate": "G9", "tier": "middle", "iteration": 1,
                    "result": "NEEDS_CHANGE", "decision": "iterate",
                    "actor": "reviewer", "cas_version": 0,
                    "evidence_ref": "review.log"})
                unit["gate_state"]["last_result"] = "NEEDS_CHANGE"
                unit["loop_state"]["last_gate_result"] = "NEEDS_CHANGE"
                break
        else:
            raise AssertionError("native goal unit missing")
        self.write_json(runtime_path, runtime)

    def receipt(self, status="PASS"):
        artifact = self.root / self.template["artifact"]
        artifact.write_bytes(b"Product candidate")
        evidence = self.root / "journey.log"
        evidence.write_bytes(b"Independent reviewer followed the documented entry point.\n")
        self.write_json(self.root / RECEIPT, {
            "schema_version": 1, "contract_sha256": self.sha((self.root / CONTRACT).read_bytes()),
            "artifact_sha256": artifact_sha256(artifact), "entrypoint": self.template["entrypoint"],
            "verifier": self.template["verifier"], "results": {"journey": {
                "status": status, "evidence": "journey.log", "evidence_sha256": self.sha(evidence.read_bytes()),
            }},
        })

    def direct_repair(self):
        preflight = tempfile.TemporaryDirectory()
        self.addCleanup(preflight.cleanup)
        protected = Path(preflight.name).resolve()
        canary = protected / "canary"
        package = {"id": "repair-journey", "action": "repair", "criteria": ["journey"],
                   "method": "repair-criterion", "estimated_rounds": 1,
                   "instruction": "Repair the witnessed journey, then rerun its player entrypoint."}
        work = self.gov / "dsh-goal-work.json"
        intent = self.profile["intent_sha256"]
        self.write_json(work, {"schema_version": 1, "intent_sha256": intent, "work_packages": [package]})
        profile_bytes = (json.dumps({**self.profile, "work_sha256": self.sha(work.read_bytes())},
                                    sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        product, repro = b"Original behavior\n", b"Original browser repro\n"
        for workspace in (self.root, canary):
            (workspace / "game").mkdir(parents=True)
            (workspace / "game/main.txt").write_bytes(product)
            (workspace / "repro.txt").write_bytes(repro)
        source = json.dumps({"main.txt": self.sha(product)}, sort_keys=True,
                            ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        receipt = protected / "preflight.json"
        both = {"mode": "workspace-write", "status": "PASS", "enforcement": "partial"}
        preflight_receipt = {
            "schema_version": 1, "session_id": "test-preflight", "workspace": str(canary),
            "recipe_sha256": "a" * 64, "status": "PASS",
            "browser": {**both, "code": "BROWSER_EXECUTED", "journey": "FAIL", "exit_code": 1},
            "build": {**both, "code": "BUILD_EXECUTED", "exit_code": 0, "artifact_sha256": "b" * 64},
        }
        self.write_json(receipt, preflight_receipt)
        return {
            "workspace": str(self.root.resolve()), "sessionId": self.request["session_id"],
            "intentSha256": intent, "criterionId": "journey", "workPackageId": package["id"],
            "receipt": str(receipt), "receiptSha256": self.sha(receipt.read_bytes()),
            "preflightWorkspace": str(canary), "preflightSessionId": "test-preflight",
            "recipeSha256": "a" * 64, "sourceSha256": self.sha(source), "sourceRoot": "game",
            "reproducer": "repro.txt", "reproducerSha256": self.sha(repro),
            "profileSha256": self.sha(profile_bytes),
        }

    def test_unconfigured_is_write_free_and_completion_cannot_bootstrap(self):
        self.native("HOLD", "NATIVE_BINDING_REQUIRED", action="complete")
        (self.root / PROFILE).unlink()
        self.native("NOT_CONFIGURED", "NO_PROFILE")
        self.native("NOT_CONFIGURED", "NO_PROFILE", action="complete")
        self.assertEqual([], list(self.gov.iterdir()))

    def test_invalid_transport_emits_one_json_without_echo(self):
        message = json.dumps(self.request).encode("utf-8")
        cases = (message + b"{}", b'{"schema_version":1,"schema_version":1}', b" " * (MAX_REQUEST + 1),
                 json.dumps({**self.request, "usage": {"rounds": False}}).encode("utf-8"),
                 json.dumps({**self.request, "goal_id": "../escape"}).encode("utf-8"))
        for raw in cases:
            with self.subTest(size=len(raw)):
                verdict = self.subprocess("dsh_goal_native.py", "--project-root", str(self.root), input=raw, exit_code=2)
                self.assertEqual({"schema_version": 1, "status": "HOLD", "code": "INVALID_REQUEST"}, verdict)
        self.assertFalse((self.root / CONTRACT).exists())

    def test_first_admit_freezes_exact_intent_scope_and_contract(self):
        self.native("HOLD", "INTENT_MISMATCH", objective=self.objective.strip())
        self.assertFalse((self.root / CONTRACT).exists())
        self.native("ALLOW", "ADMITTED", max_rounds=12, usage={"rounds": 1})
        self.assertEqual(self.objective, self.state()["original_intent"])
        admitted = self.native("ALLOW", "ADMITTED", usage={"rounds": 2})
        self.assertEqual(["tokens", "wall_clock"], admitted["budget"]["unmeasured_dimensions"])
        raw = (self.root / CONTRACT).read_bytes()
        self.assertEqual({**self.template, "schema_version": 1, "goal_id": self.request["goal_id"]}, json.loads(raw))
        self.assertEqual(self.sha(raw), admitted["contract_sha256"])
        self.native("HOLD", "SCOPE_MISMATCH", session_id="other-native-session", revision=9)
        self.native("ALLOW", "ADMITTED", revision=3, usage={"rounds": 3, "tokens": 15})
        self.native("HOLD", "STALE_REVISION", action="complete", revision=2)
        self.native("ALLOW", "ADMITTED", revision=3, usage={"rounds": 1})
        self.assertEqual(3, self.state()["native_dsh"]["revision"])
        self.assertEqual(3, self.state()["budget_consumption"]["rounds"]["used"])
        (self.root / PROFILE).unlink()
        self.native("HOLD", "CONFIG_MISSING", revision=3)

    def test_native_goal_reuses_one_unit_and_original_packet_until_verified_delivery(self):
        goal = self.request["goal_id"]
        for revision in (1, 2):
            result = self.native("ALLOW", "ADMITTED", revision=revision)
            self.assertEqual(goal, result["unit_id"])
        runtime_path = self.gov / "flow-unit-runtime.json"
        unit, = json.loads(runtime_path.read_text(encoding="utf-8"))["flow_units"]
        self.assertEqual(goal, unit["flow_unit_id"])
        self.assertEqual(self.objective, unit["goal"])
        self.assertEqual(unit["delivery_contract_sha256"], result["contract_sha256"])
        self.assertIn(self.template["criteria"]["journey"], unit["acceptance"])
        self.assertFalse((self.gov / "change-triage").exists())
        command = [sys.executable, "-X", "utf8", str(_INFRA / "verify_workflow.py"),
                   "--project-root", str(self.root), "execution-packet", "--task", goal, "--write"]
        for _ in range(2):
            subprocess.run(command, cwd=self.root, capture_output=True, check=True, timeout=15)
        packet = json.loads((self.gov / "execution-packets.json").read_text(encoding="utf-8"))["packets"][goal]
        self.assertEqual(self.objective, packet["goal"])
        self.assertEqual(unit["acceptance"], packet["acceptance_contract"]["expected_output"])
        self.assertEqual(goal, packet["work_units"][0]["flow_unit_id"])
        self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete", revision=2)
        self.receipt()
        self.bridge("accept-delivery", exit_code=2)
        self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete", revision=2)
        self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete", revision=2)
        closed, = json.loads(runtime_path.read_text(encoding="utf-8"))["flow_units"]
        self.assertEqual("completed", closed["runtime_status"])
        self.assertIsNone(closed["release_version"])

    def test_generic_goal_consumes_verified_product_and_native_owner_cannot_be_bypassed(self):
        self.write_json(self.root / CONTRACT, {**self.template, "schema_version": 1, "goal_id": self.request["goal_id"]})
        bound = self.bridge("bind-intent", "--intent", self.objective)
        self.assertEqual(self.request["goal_id"], bound["unit_id"])
        self.bridge("accept-delivery", exit_code=2)
        self.receipt()
        self.assertEqual("exit", self.bridge("accept-delivery")["decision"])
        self.assertTrue(self.bridge("accept-delivery")["replayed"])

    def test_conflicting_contract_is_preserved_and_bound_contract_bytes_cannot_drift(self):
        self.write_json(self.root / CONTRACT, {**self.template, "schema_version": 1, "goal_id": "other"})
        before = (self.root / CONTRACT).read_bytes()
        self.native("HOLD", "CONTRACT_CHANGED")
        self.assertEqual(before, (self.root / CONTRACT).read_bytes())
        self.assertFalse(self.state_path.exists())
        (self.root / CONTRACT).unlink()
        self.native("ALLOW", "ADMITTED")
        self.receipt()
        amended = (self.root / CONTRACT).read_bytes() + b"\n"
        (self.root / CONTRACT).write_bytes(amended)
        self.native("HOLD", "CONTRACT_CHANGED", action="complete")
        self.assertEqual(amended, (self.root / CONTRACT).read_bytes())

    def test_p0_blocks_missing_failure_and_tampering_then_accepts_matching_receipt(self):
        self.native("ALLOW", "ADMITTED")
        self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete")
        runtime_file = self.gov / "flow-unit-runtime.json"
        unit, = json.loads(runtime_file.read_bytes())["flow_units"]
        self.assertFalse(unit.get("gate_history"))
        self.receipt("FAIL")
        for _ in range(2):
            failure = self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete")
            self.assertEqual("iterate", failure["loop_decision"])
        unit, = json.loads(runtime_file.read_bytes())["flow_units"]
        failed, = unit["gate_history"]
        self.assertEqual("G9", failed["gate"])
        self.assertEqual("G7", unit["gate_state"]["gate_id"])
        bound = json.loads((self.gov / failed["evidence_ref"]).read_bytes())
        self.assertEqual("FAIL", bound["receipt_verdict"])
        self.receipt()
        result = self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete")
        closed, = json.loads(runtime_file.read_bytes())["flow_units"]
        self.assertEqual(["G9", "G7", "G9"], [item["gate"] for item in closed["gate_history"]])
        from checks.loop_receipts import receipt_issues
        self.assertEqual([], receipt_issues(self.root))
        self.assertEqual("PASS", result["acceptance_state"])
        self.assertEqual(["tokens", "wall_clock"], result["budget"]["unmeasured_dimensions"])
        (self.root / self.template["artifact"]).write_bytes(b"Changed after independent check")
        self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete")

    def test_measured_budget_with_accepted_work_reminds_and_continues(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 5, "tokens": 700, "seconds": 5})
        self.receipt()
        observation = {"sessions": 2, "open_steps": 0, "missing_sessions": 0,
                       "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "ab" * 16, "observation": observation}
        reminded = self.native("ALLOW", "TREE_BUDGET_REMINDER", action="tree-stop",
                               tree=tree,
                               usage={"rounds": 6, "tokens": 900, "seconds": 60})
        self.assertEqual("RUNNING", reminded["goal_state"])
        self.assertNotIn("tree_stop", reminded)
        self.assertFalse(reminded.get("checkpoint_materialized"))
        self.assertTrue(self.state()["path_state"]["paths"][0]["budget_triggered"]["wall_clock"])
        self.assertNotIn("ask_contract", json.dumps(reminded))
        accepted = self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete",
                               revision=3, usage={"rounds": 7, "seconds": 61})
        self.assertEqual("PASS", accepted["acceptance_state"])

    def test_tree_stop_requires_path_switch_tail_and_new_revision_before_resuming(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1, "tokens": 600, "seconds": 5})
        self.make_progress_visible()
        observation = {"sessions": 2, "open_steps": 1, "missing_sessions": 0,
                       "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "ab" * 16, "observation": observation}
        before = self.state_path.read_bytes()
        self.native("HOLD", "TREE_BUDGET_NOT_REACHED", action="tree-stop", tree=tree,
                    usage={"rounds": 1, "tokens": 999, "seconds": 59})
        self.native("HOLD", "STALE_REVISION", action="tree-stop", tree=tree, revision=2,
                    usage={"rounds": 1, "tokens": 1_025, "seconds": 59})
        self.assertEqual(before, self.state_path.read_bytes())
        stopped = self.native("HOLD", "PATH_SWITCH_REQUIRED", action="tree-stop", tree=tree,
                              usage={"rounds": 1, "tokens": 1_025, "seconds": 59})
        self.assertEqual("RUNNING", stopped["goal_state"])
        self.assertEqual("PENDING", stopped["tree_stop"]["status"])
        self.assertEqual(["tokens"], stopped["tree_stop"]["dimensions"])
        self.assertTrue(stopped["path_state"]["switch_pending"])
        self.assertTrue(stopped["trigger_id"])
        self.native("HOLD", "NATIVE_RESUME_REQUIRED", revision=1)
        tail = {**tree, "observation": {**observation, "open_steps": 0, "missing_usage": 1}}
        measured = {"rounds": 1, "tokens": 1_063, "seconds": 60}
        self.native("HOLD", "TREE_STOP_MISMATCH", action="tree-settle",
                    tree={**tail, "id": "12" * 16}, usage=measured)
        settled = self.native("HOLD", "TREE_TAIL_RECORDED", action="tree-settle",
                              tree=tail, usage=measured)
        self.assertEqual("INCOMPLETE", settled["tree_stop"]["status"])
        self.assertEqual(1_063, settled["budget"]["zones"]["tokens"]["used"])
        before = self.state_path.read_bytes()
        self.native("HOLD", "TREE_TAIL_RECORDED", action="tree-settle",
                    tree=tail, usage=measured)
        self.assertEqual(before, self.state_path.read_bytes())
        status = self.bridge("status")
        token = status["path_state"]["pending_switch"]["trigger_id"]
        self.bridge("path-switch", "--path-id", "path-2", "--switch-type", "probe-prototype",
                    "--idea", "Probe the unknown with a prototype",
                    "--unresolved-findings", "The unknown step is still failing",
                    "--stagnation-evidence", "trigger_id=" + token)
        admitted = self.native("ALLOW", "ADMITTED", revision=3,
                               usage={"rounds": 2, "tokens": 1_063, "seconds": 60})
        self.assertEqual(3, admitted["tree_stop"]["resumed_revision"])
        self.assertEqual("path-2", admitted["current_path_id"])
        self.assertEqual(
            1_063 + 1_000, admitted["path_budget"]["tokens"]["line"])

    def test_tree_budget_invisible_progress_only_reminds(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1, "tokens": 600, "seconds": 5})
        observation = {"sessions": 2, "open_steps": 1, "missing_sessions": 0,
                       "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "cd" * 16, "observation": observation}
        reminded = self.native("ALLOW", "TREE_BUDGET_REMINDER", action="tree-stop",
                               usage={"rounds": 2, "tokens": 1_025, "seconds": 59},
                               tree=tree)
        self.assertIn("PROGRESS_UNAVAILABLE_REMINDER_ONLY",
                      reminded.get("disclosures", []))
        self.assertNotIn("disclosure", reminded)
        self.assertNotIn("tree_stop", reminded)
        state = self.state()
        self.assertNotIn("tree_stop", state)
        self.assertTrue(state["path_state"]["paths"][0]["budget_triggered"]["tokens"])
        self.assertFalse(state["path_state"]["switch_pending"])
        self.assertFalse(state["path_state"]["parked"])

    def test_authorized_resume_after_abort_clears_flags_and_admits(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1, "tokens": 600, "seconds": 5})
        self.make_progress_visible()
        self.native("HOLD", "PATH_SWITCH_REQUIRED", revision=2,
                    usage={"rounds": 2, "tokens": 1_025, "seconds": 10})
        self.bridge("ruling", "--decision", "abort")
        self.bridge("checkpoint")
        # FIX-690 K1 (design 3.4): an authorized resume must name a real
        # user decision row — an arbitrary nonempty string is refused.
        (self.gov / "decision-log.md").write_text(
            "# 当前项目决策记录\n\n"
            "| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| DEC-911 | 2026-12-19 | 用户 | 继续 native-goal-83 的授权续跑 | 事实依据 |\n",
            encoding="utf-8")
        refused = self.bridge("ruling", "--decision", "continue",
                              "--authorized-by", "fixture user", exit_code=2)
        self.assertEqual("unauthorized_resume", refused["code"])
        resumed = self.bridge("ruling", "--decision", "continue",
                              "--authorized-by", "DEC-911")
        self.assertEqual("RUNNING", resumed["state"])
        admitted = self.native("ALLOW", "ADMITTED", revision=3,
                               usage={"rounds": 3, "tokens": 1_025, "seconds": 10})
        self.assertFalse(admitted["path_state"]["switch_pending"])
        self.assertFalse(admitted["path_state"]["parked"])

    def test_record_error_response_uses_disk_snapshot(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1, "tokens": 600, "seconds": 5})
        self.make_progress_visible()
        observation = {"sessions": 2, "open_steps": 1, "missing_sessions": 0,
                       "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "ef" * 16, "observation": observation}
        self.native("HOLD", "PATH_SWITCH_REQUIRED", action="tree-stop", tree=tree,
                    usage={"rounds": 1, "tokens": 1_025, "seconds": 59})
        settled = self.native("HOLD", "TREE_TAIL_RECORDED", action="tree-settle",
                              tree=tree,
                              usage={"rounds": 1, "tokens": 1_025, "seconds": 59})
        self.assertEqual("INCOMPLETE", settled["tree_stop"]["status"])
        runtime_path = self.gov / "flow-unit-runtime.json"
        runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
        for unit in runtime["flow_units"]:
            if unit["flow_unit_id"] == self.request["goal_id"]:
                unit["gate_history"].append({
                    "gate": "G9", "tier": "middle", "iteration": 2,
                    "result": "APPROVED", "decision": "advance",
                    "actor": "reviewer", "cas_version": 1,
                    "evidence_ref": "review-2.log"})
                unit["gate_state"]["last_result"] = "APPROVED"
                unit["loop_state"]["last_gate_result"] = "APPROVED"
                unit["loop_state"]["cas_version"] = 1
        self.write_json(runtime_path, runtime)
        artifact = self.state()
        artifact["budget_config"].pop("tokens")
        artifact["budget_consumption"].pop("tokens")
        self.write_json(self.state_path, artifact)
        before = self.state_path.read_bytes()
        verdict = self.native("HOLD", "BUDGET_RECORD_INVALID", revision=2,
                              usage={"rounds": 2, "tokens": 100})
        self.assertEqual("RUNNING", verdict.get("goal_state"), verdict)
        self.assertTrue(verdict["path_state"]["switch_pending"])
        self.assertEqual(artifact["revision"], verdict["artifact_revision"])
        self.assertEqual(before, self.state_path.read_bytes())

    def test_snapshot_emits_progress_summary_once(self):
        admitted = self.native("ALLOW", "ADMITTED")
        self.assertIn("path_state", admitted)
        self.assertNotIn("progress_summary", admitted)

    def test_open_obligations_and_goal_linked_locks_prevent_completion(self):
        self.native("ALLOW", "ADMITTED")
        self.receipt()
        locks = self.gov / "agent-locks.json"
        self.write_json(locks, {"active_tasks": {"FIX-434": {"coordinator_session": "other-session",
                                                          "spawned_at": "now", "target_files": []}},
                                "file_locks": {}})
        self.write_json(self.gov / "execution-packets.json", {"packets": {"FIX-434": {"goal_link": {
            "goal_id": self.request["goal_id"],
        }}}})
        self.native("HOLD", "ACTIVE_GOAL_WORK", action="complete")
        locks.unlink()
        obligations = [{"obligation_id": "handoff-check"}]
        self.bridge("checkpoint", "--obligations", "handoff-check")
        result = self.native("HOLD", "OPEN_OBLIGATIONS", action="complete", revision=2)
        self.assertEqual(1, result["open_obligations"])
        self.assertNotIn("handoff-check", json.dumps(result))
        self.assertEqual(obligations, self.state()["obligations"])
        self.bridge("checkpoint", "--clear-obligations")
        self.assertEqual([], self.state()["obligations"])
        self.receipt("FAIL")
        self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete", revision=2)
        self.receipt()
        self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete", revision=2)

    def test_native_plan_keeps_estimates_after_budget_warning(self):
        admitted = self.native("ALLOW", "ADMITTED")
        self.receipt("FAIL")
        (self.gov / "plan-tracker.md").write_text(
            "# Fixture\n\n### 优先级一览\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n| --- | --- | --- | --- | --- | --- |\n"
            "| P0 | FIX-434 | repair journey | — | 1.0 | ⏳ 待执行 |\n"
            "| P1 | FIX-435 | small repair | — | 1.0 | ⏳ 待执行 |\n",
            encoding="utf-8",
        )
        common = {"goal_id": self.request["goal_id"], "contract_sha256": admitted["contract_sha256"],
                  "criteria": ["journey"], "action": "repair"}
        self.write_json(self.gov / "execution-packets.json", {"packets": {
            "FIX-434": {"goal_link": {**common, "estimated_rounds": 3}},
            "FIX-435": {"goal_link": {**common, "estimated_rounds": 1}},
        }})
        normal = self.native("ALLOW", "ADMITTED", usage={"rounds": 2})["plan"]
        self.assertEqual({"journey": "repair"}, normal["criterion_gaps"])
        self.assertEqual({"FIX-434", "FIX-435"},
                         {task["task_id"] for task in normal["recommendations"]})
        warned = self.native("ALLOW", "ADMITTED", usage={"rounds": 8})["plan"]
        self.assertEqual({"FIX-434", "FIX-435"},
                         {task["task_id"] for task in warned["recommendations"]})

    def test_direct_repair_binds_first_failure_and_completion_still_needs_independent_receipt(self):
        hint = self.direct_repair()
        (self.root / "game/dist").mkdir()
        (self.root / "game/dist/old-output").write_text("excluded", encoding="utf-8")
        first = self.native("ALLOW", "ADMITTED", direct_repair=hint)
        self.assertTrue(first["direct_repair_attested"])
        self.assertTrue(first["plan"]["direct_repair"])
        self.assertEqual({"journey": "repair"}, first["plan"]["criterion_gaps"])
        self.assertEqual([hint["workPackageId"]], [item["id"] for item in first["plan"]["work_packages"]])
        self.assertFalse((self.gov / "plan-tracker.md").exists())
        self.assertFalse((self.gov / "execution-packets.json").exists())
        direct_work = {"work_package_id": hint["workPackageId"], "criterion_id": hint["criterionId"],
                       "preflight_receipt_sha256": hint["receiptSha256"]}
        artifact = self.state()
        self.assertEqual(direct_work, artifact["direct_work"])
        self.assertEqual({"session_id", "revision", "profile_sha256"}, artifact["native_dsh"].keys())
        stored_bytes = self.state_path.read_bytes()
        status = self.bridge("status")
        self.assertEqual({"goal_id": first["goal_id"], "contract_sha256": first["contract_sha256"], **direct_work},
                         status["execution_packet"])
        self.assertEqual(first["budget"]["zones"], status["zones"])
        self.assertEqual(stored_bytes, self.state_path.read_bytes())

        (self.root / "game/main.txt").write_text("Actual repair", encoding="utf-8")
        claim = {**hint, "contractSha256": first["contract_sha256"]}
        follow = self.native("ALLOW", "ADMITTED", direct_repair=claim)
        self.assertTrue(follow["plan"]["direct_repair"])
        fresh_host = self.native("ALLOW", "ADMITTED", direct_repair=hint)
        self.assertNotIn("direct_repair", fresh_host["plan"])
        self.assertNotIn("direct_repair_attested", fresh_host)
        self.assertEqual(status["execution_packet"], self.bridge("status")["execution_packet"])

        preflight = Path(hint["receipt"])
        receipt_bytes = preflight.read_bytes()
        preflight.write_bytes(receipt_bytes + b"\n")
        stale_receipt = self.native("ALLOW", "ADMITTED", direct_repair=claim)
        self.assertEqual("DIRECT_REPAIR_EVIDENCE_INVALID", stale_receipt["direct_repair_code"])
        self.assertNotIn("direct_repair", stale_receipt["plan"])
        self.assertEqual(direct_work, self.state()["direct_work"])
        preflight.write_bytes(receipt_bytes)

        self.native("HOLD", "DELIVERY_ACCEPTANCE_FAILED", action="complete")
        self.receipt()
        plan = self.native("ALLOW", "ADMITTED", direct_repair=claim)["plan"]
        self.assertEqual("CHECK_COMPLETION", plan["state"])
        self.assertNotIn("direct_repair", plan)
        self.native("ALLOW", "DELIVERY_ACCEPTED", action="complete")

    def test_direct_plan_reuses_one_locked_goal_load_and_checks_live_locks_and_budget(self):
        hint = self.direct_repair()
        with (
            patch.dict(os.environ, {"GOVERNANCE_GOAL_BRIDGE": "on", "GOVERNANCE_GOAL_BRIDGE_DISABLED": ""}),
            patch.object(native_policy.bridge, "_load_artifact", wraps=native_policy.bridge._load_artifact) as load,
        ):
            first = native_policy.run(self.root.resolve(), {**self.request, "direct_repair": hint})
            self.assertEqual("ADMITTED", first["code"])
            self.assertTrue(first["plan"]["direct_repair"])
            self.assertEqual(1, load.call_count)

        claim = {**hint, "contractSha256": first["contract_sha256"]}
        self.write_json(self.gov / "agent-locks.json", {
            "active_tasks": {"FIX-501": {"spawned_at": "now", "coordinator_session": "other-session",
                                        "target_files": []}}, "file_locks": {},
        })
        self.write_json(self.gov / "execution-packets.json", {"packets": {"FIX-501": {"goal_link": {
            "goal_id": first["goal_id"], "contract_sha256": first["contract_sha256"],
            "criteria": ["journey"], "action": "repair",
        }}}})
        overlap = self.native("ALLOW", "ADMITTED", direct_repair=claim)
        self.assertNotIn("direct_repair", overlap["plan"])
        self.assertEqual(1, overlap["plan"]["in_flight_count"])
        runtime = json.loads((self.gov / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        for unit in runtime["flow_units"]:
            if unit["flow_unit_id"] == self.request["goal_id"]:
                unit.setdefault("gate_history", []).append({
                    "gate": "G9", "result": "NEEDS_CHANGE", "decision": "iterate",
                    "actor": "reviewer", "iteration": 1, "evidence_ref": "review.log"})
        self.write_json(self.gov / "flow-unit-runtime.json", runtime)
        stop = self.native("HOLD", "PATH_SWITCH_REQUIRED", direct_repair=claim,
                           usage={"rounds": 10, "tokens": 1_200, "seconds": 20})
        self.assertNotIn("plan", stop)
        self.assertTrue(stop["path_state"]["switch_pending"])
        status = self.bridge("status")
        self.assertEqual("RUNNING", status["state"])
        self.assertEqual(1_200, status["zones"]["tokens"]["used"])
        self.assertEqual(hint["workPackageId"], status["execution_packet"]["work_package_id"])

    def test_adapter_round_limit_edit_is_recorded_idempotently(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1})
        edit = {"old_max_rounds": 10, "new_max_rounds": 15,
                "rounds_started": 10, "reason": "resume_after_rounds_exhausted"}
        first = self.native("ALLOW", "ADMITTED", revision=2,
                            usage={"rounds": 2},
                            adapter_round_limit_edit=edit)
        self.assertTrue(first["round_limit_extension_recorded"])
        state = self.state()["path_state"]
        self.assertEqual(1, len(state["paths"][0]["round_limit_extensions"]))
        self.assertEqual(1, len(state["round_limit_extensions"]))
        self.assertEqual(0, state["round_limit_extensions"][0]["artifact_revision"])
        again = self.native("ALLOW", "ADMITTED", revision=3,
                            usage={"rounds": 3},
                            adapter_round_limit_edit=edit)
        self.assertTrue(again["round_limit_extension_recorded"])
        self.assertEqual(1, len(self.state()["path_state"]["round_limit_extensions"]))
        changed = {**edit, "new_max_rounds": 23}
        self.native("ALLOW", "ADMITTED", revision=4,
                    usage={"rounds": 4},
                    adapter_round_limit_edit=changed)
        self.assertEqual(2, len(self.state()["path_state"]["round_limit_extensions"]))
        bad = {**edit, "new_max_rounds": 5}
        self.subprocess("dsh_goal_native.py", "--project-root", str(self.root),
                        input=json.dumps({**self.request, "revision": 5,
                                          "usage": {"rounds": 5},
                                          "adapter_round_limit_edit": bad}).encode("utf-8"),
                        exit_code=2)

    def test_parked_goal_returns_goal_parked_with_handoff(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1})
        artifact = self.state()
        artifact["state"] = "PARKED"
        artifact["path_state"] = bridge_snapshot = {
            "current_path_id": "path-1",
            "paths": [{"path_id": "path-1", "switch_type": None,
                       "idea": "", "accepted_results": 0, "work_rounds": 0}],
            "parked": True,
            "handoff": {"handoff_id": "h" * 16, "trigger_id": "t" * 12,
                        "tried_paths": [], "needs_user_decision": None},
            "switch_pending": False,
        }
        self.write_json(self.state_path, artifact)
        verdict = self.native("HOLD", "GOAL_PARKED", revision=2)
        self.assertEqual("PARKED", verdict["goal_state"])
        self.assertEqual("h" * 16, verdict["handoff"]["handoff_id"])
        self.assertIn("switch_menu", verdict)

    # ── FIX-690 §3.1 (N-16): the adapter's optional ``line_key`` ──────
    def test_line_key_refuses_only_the_parked_line_and_absent_mapping_passes(self):
        """Design §3.1 / N-16/§3.8: exact refusal by line, adapter tier.

        The host may map a unit or child session to ``<task>:<gate>``; a
        request carrying the parked line is refused for THAT request only,
        while a request without any line attribution is a target-level
        public usage record and passes (the parked line's work is already
        blocked by the task row and the review registration guard).
        """
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1})
        artifact = self.state()
        artifact["path_state"]["line_parked"] = {
            "FIX-690:G6": {"trigger_id": "t" * 12,
                           "parked_at": "2026-12-19T00:00:00",
                           "handoff": {"trigger_review": "REVIEW-FIX-690-R3"}},
        }
        self.write_json(self.state_path, artifact)
        self.native("HOLD", "PATH_SWITCH_REQUIRED", revision=2,
                    usage={"rounds": 2}, line_key="FIX-690:G6")
        allowed = self.native("ALLOW", "ADMITTED", revision=2,
                              usage={"rounds": 2})
        self.assertEqual("RUNNING", allowed["goal_state"])

    def test_line_key_request_field_is_validated(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1})
        raw = json.dumps({**self.request, "revision": 2,
                          "usage": {"rounds": 2},
                          "line_key": "not-a-line-key"}).encode("utf-8")
        verdict = self.subprocess(
            "dsh_goal_native.py", "--project-root", str(self.root),
            input=raw, exit_code=2)
        self.assertEqual({"schema_version": 1, "status": "HOLD",
                          "code": "INVALID_REQUEST"}, verdict)

    def test_invalid_direct_repair_evidence_keeps_ordinary_admission(self):
        hint = self.direct_repair()
        for update in ({"sessionId": "wrong-session"}, {"sourceSha256": "b" * 64},
                       {"profileSha256": "c" * 64}, {"preflightWorkspace": str(self.root.resolve())},
                       {"receiptSha256": "d" * 64}, {"workPackageId": "wrong-package"}):
            with self.subTest(update=update):
                verdict = self.native("ALLOW", "ADMITTED", direct_repair={**hint, **update})
                self.assertEqual("DIRECT_REPAIR_EVIDENCE_INVALID", verdict["direct_repair_code"])
                self.assertNotIn("direct_repair", verdict["plan"])
                self.assertNotIn("direct_work", self.state())
                self.state_path.unlink()
                (self.root / CONTRACT).unlink()

        path = Path(hint["receipt"])
        evidence = json.loads(path.read_text(encoding="utf-8"))
        evidence["browser"]["journey"] = "PASS"
        self.write_json(path, evidence)
        verdict = self.native("ALLOW", "ADMITTED", direct_repair={**hint, "receiptSha256": self.sha(path.read_bytes())})
        self.assertEqual("DIRECT_REPAIR_EVIDENCE_INVALID", verdict["direct_repair_code"])
        self.assertNotIn("direct_repair", verdict["plan"])


if __name__ == "__main__":
    unittest.main()
