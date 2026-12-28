"""FIX-688 — budget lines and stagnation trigger path review, not parking.

Every test maps to a DR from design-v9 §0.4 and a reading from §2.8:
DR1 accepted work is never interrupted; DR2 budget lines are per path and
a no-result line ends the path; DR3 stagnation changes path without a
budget line; DR4 path records/progress summary are visible; DR5 no ask
contract is emitted; DR6 park + handoff + resume; DR7 machine shape
checks; DR8 rollback switch and legacy records.
"""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
_PROTOCOL = _INFRA_DIR.parent / "references" / "behavior-protocol.md"
_DETAILS = _INFRA_DIR.parent / "references" / "behavior-contract-details.md"
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import goal_bridge as gb  # noqa: E402
import goal_planning  # noqa: E402
from delivery_acceptance import CONTRACT, RECEIPT, artifact_sha256  # noqa: E402


class mock_env:
    def __init__(self, name, value):
        self.name = name
        self.value = value
        self._saved = None

    def __enter__(self):
        self._saved = os.environ.get(self.name)
        os.environ[self.name] = self.value
        return self

    def __exit__(self, *exc_info):
        if self._saved is None:
            os.environ.pop(self.name, None)
        else:
            os.environ[self.name] = self._saved
        return False


class PathSwitchTestCase(unittest.TestCase):
    GOAL = "fix688-goal"
    INTENT = "Keep the user's long-running goal moving without budget parking."

    def setUp(self):
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp_ctx.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)
        self.contract = {
            "schema_version": 1, "goal_id": self.GOAL, "artifact": "dist.txt",
            "release_version": "1.0.0", "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        contract_bytes = json.dumps(self.contract).encode("utf-8")
        (self.root / CONTRACT).write_bytes(contract_bytes)
        self.contract_sha256 = hashlib.sha256(contract_bytes).hexdigest()
        self.artifact = self.root / "dist.txt"
        self.artifact.write_bytes(b"candidate")
        evidence = self.root / "journey.log"
        evidence.write_bytes(b"Independent reviewer observed the normal entrypoint.\n")
        self.proof = {"evidence": evidence.name,
                      "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()}

    def tearDown(self):
        self._tmp_ctx.cleanup()

    # ── helpers ────────────────────────────────────────────────────────

    def bind(self, config=None):
        if config is not None:
            gb.record_execution(self.GOAL, governance_dir=self.gov, config=config)
        bound = gb.bind_intent(self.GOAL, intent=self.INTENT, governance_dir=self.gov)
        self.assertFalse(bound.get("error"), bound)
        return bound

    def record(self, **kw):
        return gb.record_execution(self.GOAL, governance_dir=self.gov, **kw)

    def status(self):
        return gb.goal_status(self.GOAL, governance_dir=self.gov)

    def artifact_state(self):
        return json.loads((self.gov / "goal-bridge" / (self.GOAL + ".json"))
                          .read_text(encoding="utf-8"))

    def runtime(self):
        path = self.gov / "flow-unit-runtime.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def runtime_write(self, data):
        (self.gov / "flow-unit-runtime.json").write_text(
            json.dumps(data), encoding="utf-8")

    def unit(self):
        for item in self.runtime()["flow_units"]:
            if item["flow_unit_id"] == self.GOAL:
                return item
        raise AssertionError("goal unit missing")

    def approve(self, decision="advance"):
        data = self.runtime()
        for item in data["flow_units"]:
            if item["flow_unit_id"] == self.GOAL:
                item.setdefault("gate_history", []).append({
                    "gate": "G9", "result": "APPROVED", "decision": decision,
                    "actor": "independent-reviewer", "iteration": 1,
                    "evidence_ref": "review.log",
                })
        self.runtime_write(data)

    def receipt(self, status="PASS"):
        (self.gov / RECEIPT).write_text(json.dumps({
            "schema_version": 1, "contract_sha256": self.contract_sha256,
            "artifact_sha256": artifact_sha256(self.artifact),
            "entrypoint": "/", "verifier": "independent-qa",
            "results": {"journey": {"status": status, **self.proof}},
        }), encoding="utf-8")

    def make_visible(self):
        data = self.runtime()
        if len(data["flow_units"]) == 1:
            self.add_child()

    def add_child(self, unit_id="child-1"):
        data = self.runtime()
        data["flow_units"].append({
            "flow_unit_id": unit_id, "parent_unit_id": self.GOAL,
            "task_id": "FIX-688", "runtime_status": "active",
            "gate_history": [], "gate_state": {"gate_id": "G9", "status": "pending",
                                               "last_result": None},
            "loop_state": {"last_gate_result": None},
        })
        self.runtime_write(data)

    def switch(self, path_id, switch_type=None, idea=None, evidence=None,
               unresolved="Repeated failing assertion in the reviewed step"):
        return gb.record_path_switch(
            self.GOAL, path_id=path_id,
            switch_type=switch_type or "narrow-step",
            idea=idea or "Split the failing step into a smaller verified step",
            stagnation_evidence=evidence or "no accepted result after review",
            unresolved_findings=unresolved,
            governance_dir=self.gov)

    def write_user_decision(self, dec_id="DEC-900",
                            content="继续 fix688-goal 的授权续跑"):
        """Live5 decision row (FIX-690 3.4: only real user DEC ids authorize)."""
        (self.gov / "decision-log.md").write_text(
            "# 当前项目决策记录\n\n"
            "| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| {0} | 2026-12-19 | 用户 | {1} | 事实依据 |\n".format(
                dec_id, content), encoding="utf-8")

    def write_new_evd(self, evd_id="EVD-880"):
        """One hot evidence row used as the 'new information' for re-entry."""
        path = self.gov / "evidence-log.md"
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(
            existing + "| {0} | FIX-688 | 换路径 | New evidence row | "
            "事实依据 | - | coordinator | 2026-12-19 | G9 | 已登记 |\n".format(evd_id),
            encoding="utf-8")

    def switch_with_trigger(self, path_id, switch_type=None, idea=None):
        state = self.status()
        token = (state.get("path_state", {}).get("pending_switch") or {}).get("trigger_id")
        if token is None:
            handoff = state.get("path_state", {}).get("handoff") or {}
            token = handoff.get("trigger_id")
        return self.switch(path_id, switch_type, idea,
                           "observed no accepted result trigger_id={0}".format(token))

    def drive_to_switch(self, **measure):
        base = {"rounds": 1, "tokens": 100, "seconds": 10}
        base.update(measure)
        self.record(**base)
        return self.record(**base)

    def ensure_bound(self):
        if not (self.gov / "goal-bridge" / (self.GOAL + ".json")).exists():
            self.bind()

    def drive_to_parked(self):
        self.ensure_bound()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(tokens=1_500_000)
        self.switch_with_trigger("path-2", "probe-prototype", "Probe the unknown with a prototype")
        self.record(rounds=2, tokens=3_000_000)
        self.switch_with_trigger("path-3", "research-precedent", "Research industry precedent")
        parked = self.record(rounds=3, tokens=4_500_000)
        self.assertEqual("parked", parked["path_review"]["result"], parked)
        return parked

    # ── DR1: accepted work is not interrupted ─────────────────────────

    def test_dr1_screenshot_over_line_with_accepted_work_only_reminds(self):
        self.bind()
        self.approve()
        result = self.record(rounds=40, tokens=9_020_000, seconds=40_380)
        self.assertFalse(result.get("error"), result)
        self.assertEqual("RUNNING", result["state"])
        self.assertEqual("continue", result["path_review"]["result"])
        self.assertFalse(self.status()["path_state"].get("switch_pending"))
        self.assertFalse(self.status()["path_state"].get("parked"))
        self.assertIn("tokens", result["path_review"]["advisory_dimensions"])
        self.assertEqual(1_400_000, result["path_review"]["path_budget"]["tokens"]["line"])
        self.assertNotIn("ask_contract", json.dumps(result))

    def test_dr1_user_limit_with_accepted_work_only_reminds(self):
        config = json.loads(json.dumps(gb.DEFAULT_BUDGET_CONFIG))
        config["tokens"].update({"limit": 1_000_000, "source": "user",
                                 "danger_ratio": 1.0})
        self.bind(config=config)
        self.approve()
        result = self.record(rounds=1, tokens=1_200_000, seconds=10)
        self.assertEqual("RUNNING", result["state"])
        self.assertEqual("continue", result["path_review"]["result"])
        self.assertEqual(1_000_000, result["path_review"]["path_budget"]["tokens"]["line"])
        self.assertFalse(self.status()["path_state"].get("switch_pending"))

    def test_dr1_budget_line_with_progress_only_reminds(self):
        self.bind()
        self.make_visible()
        self.approve()
        baseline = self.record(rounds=1, tokens=100, seconds=10)
        self.assertFalse(baseline.get("error"), baseline)
        self.assertFalse(baseline["path_state"]["switch_pending"])
        reminded = self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.assertEqual("continue", reminded["path_review"]["result"])
        self.assertEqual("budget_line_with_progress",
                         reminded["path_review"]["reason"])
        self.assertFalse(reminded["path_state"]["switch_pending"])
        self.assertFalse(reminded["path_state"]["parked"])

    # ── DR2: budget lines are per path ────────────────────────────────

    def test_dr2_budget_line_no_result_switches_and_new_path_gets_new_line(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        triggered = self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.assertEqual("switch_required", triggered["path_review"]["result"])
        self.assertTrue(triggered["path_review"]["reason"].startswith("budget_line_no_result:"))
        state = self.status()
        self.assertTrue(state["path_state"]["switch_pending"])
        pending = state["path_state"]["pending_switch"]
        self.assertTrue(pending["trigger_id"])
        self.assertEqual("path-1", pending["path_id"])
        self.assertEqual("path-1", state["current_path_id"])
        self.assertTrue(triggered["path_review"]["menu"])
        refused = self.record(rounds=3, tokens=1_500_000, seconds=21)
        self.assertEqual(gb.CODE_PATH_SWITCH_REQUIRED, refused["code"])
        self.assertEqual("path-1", refused["current_path_id"])
        self.assertIn("artifact_revision", refused)

        switched = self.switch_with_trigger(
            "path-2", "probe-prototype", "Probe the unknown with a prototype")
        self.assertFalse(switched.get("error"), switched)
        self.assertEqual("RUNNING", switched["state"])
        self.assertEqual("path-2", switched["current_path_id"])
        self.assertFalse(switched["path_state"]["switch_pending"])
        state = self.status()
        self.assertEqual(1_500_000, state["path_budget"]["tokens"]["baseline"])
        self.assertEqual(2_900_000, state["path_budget"]["tokens"]["line"])
        triggered_again = self.record(rounds=4, tokens=3_000_000, seconds=30)
        self.assertEqual("switch_required", triggered_again["path_review"]["result"])
        self.assertIn("tokens", triggered_again["path_review"]["reason"])

    def test_dr2_switch_pending_progress_cancels_and_continues_old_path(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.approve()
        before = self.artifact_state()["revision"]
        result = self.record(rounds=3, tokens=1_500_000, seconds=21)
        self.assertEqual("continue", result["path_review"]["result"])
        self.assertEqual("accepted_after_trigger", result["path_review"]["reason"])
        artifact = self.artifact_state()
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertEqual("path-1", artifact["path_state"]["current_path_id"])
        self.assertEqual(before + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_dr2_parked_progress_resumes_original_path(self):
        self.drive_to_parked()
        self.approve()
        result = self.record(rounds=4, tokens=1_500_000, seconds=40)
        self.assertEqual("continue", result["path_review"]["result"])
        self.assertEqual("accepted_after_park", result["path_review"]["reason"])
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])
        self.assertEqual("path-3", artifact["path_state"]["current_path_id"])

    def test_dr2_authorized_ruling_reopens_switch_pending_path_once(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=1_500_000, seconds=20)
        before = self.artifact_state()["revision"]
        refused = gb.record_ruling(self.GOAL, decision="continue",
                                   governance_dir=self.gov)
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"])
        # FIX-690 3.4 (DEC-592 (1)): a nonempty arbitrary signature is no
        # longer accepted; only a real user decision row authorizes.
        self.write_user_decision(dec_id="DEC-920")
        self.assertEqual(
            gb.CODE_UNAUTHORIZED_RESUME,
            gb.record_ruling(self.GOAL, decision="continue",
                             authorized_by="fixture user",
                             governance_dir=self.gov)["code"])
        ruled = gb.record_ruling(self.GOAL, decision="continue",
                                 authorized_by="DEC-920",
                                 governance_dir=self.gov)
        self.assertFalse(ruled.get("error"), ruled)
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertEqual("path-1", artifact["path_state"]["current_path_id"])
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertEqual(before + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])

    # ── DR3: stagnation changes path without a budget line ─────────────

    def test_p1_3_switch_pending_abort_then_authorized_resume_clears_flags(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        triggered = self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.assertEqual("switch_required", triggered["path_review"]["result"])
        blocked = gb.record_ruling(self.GOAL, decision="abort",
                                   governance_dir=self.gov)
        self.assertEqual("BLOCKED", blocked["state"])
        self.assertTrue(self.artifact_state()["path_state"]["switch_pending"])
        before = self.artifact_state()["revision"]
        materialized = gb.write_checkpoint(self.GOAL, governance_dir=self.gov)
        self.assertEqual("BLOCKED", materialized["state"])
        self.write_user_decision(dec_id="DEC-921")
        resumed = gb.record_ruling(self.GOAL, decision="continue",
                                   authorized_by="DEC-921",
                                   governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertIsNone(artifact["path_state"]["pending_switch"])
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])
        self.assertEqual(before + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_p1_3_parked_abort_then_authorized_resume_clears_flags(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.drive_to_parked()
        blocked = gb.record_ruling(self.GOAL, decision="abort",
                                   governance_dir=self.gov)
        self.assertEqual("BLOCKED", blocked["state"])
        before = self.artifact_state()
        self.assertTrue(before["path_state"]["parked"])
        self.assertIsNotNone(before["path_state"]["handoff"])
        gb.write_checkpoint(self.GOAL, governance_dir=self.gov)
        self.write_user_decision(dec_id="DEC-922")
        resumed = gb.record_ruling(self.GOAL, decision="continue",
                                   authorized_by="DEC-922",
                                   governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertIsNone(artifact["path_state"]["handoff"])
        self.assertEqual(1, len(artifact["path_state"]["handoff_history"]))
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])
        self.assertEqual(before["revision"] + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_p1_4_parked_authorized_resume(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.drive_to_parked()
        before = self.artifact_state()["revision"]
        self.write_user_decision(dec_id="DEC-923")
        self.assertEqual(
            gb.CODE_UNAUTHORIZED_RESUME,
            gb.record_ruling(self.GOAL, decision="continue",
                             authorized_by="fixture user",
                             governance_dir=self.gov)["code"])
        resumed = gb.record_ruling(self.GOAL, decision="continue",
                                   authorized_by="DEC-923",
                                   governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertIsNone(artifact["path_state"]["handoff"])
        self.assertEqual(before + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_p1_4_parked_unauthorized_resume_refused(self):
        self.drive_to_parked()
        before = self.artifact_state()
        refused = gb.record_ruling(self.GOAL, decision="continue",
                                   governance_dir=self.gov)
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"])
        # FIX-690 3.4 (DEC-592 (1)): an arbitrary nonempty signature is an
        # unauthorized resume too — only a real user decision row works.
        arbitrary = gb.record_ruling(self.GOAL, decision="continue",
                                     authorized_by="fixture user",
                                     governance_dir=self.gov)
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, arbitrary["code"])
        self.assertIn("DEC-<n>", arbitrary["detail"])
        artifact = self.artifact_state()
        self.assertEqual("PARKED", artifact["state"])
        self.assertTrue(artifact["path_state"]["parked"])
        self.assertEqual(before["revision"], artifact["revision"])
        self.assertEqual(before["path_state"]["last_recovery_revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_p1_4_parked_abort_blocks_and_preserves_handoff(self):
        parked = self.drive_to_parked()
        before = self.artifact_state()
        original = parked["path_review"]["handoff"]
        blocked = gb.record_ruling(self.GOAL, decision="abort",
                                   governance_dir=self.gov)
        self.assertEqual("BLOCKED", blocked["state"])
        artifact = self.artifact_state()
        self.assertTrue(artifact["path_state"]["parked"])
        self.assertEqual(original["handoff_id"], artifact["path_state"]["handoff"]["handoff_id"])
        self.assertEqual(before["revision"], artifact["revision"])
        self.assertEqual(before["path_state"]["last_recovery_revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_p1_4_legacy_checkpointed_path_switch_recovers(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        artifact = self.artifact_state()
        artifact["state"] = "CHECKPOINTED"
        artifact.pop("path_state", None)
        (self.gov / "goal-bridge" / (self.GOAL + ".json")).write_text(
            json.dumps(artifact), encoding="utf-8")
        status = self.status()
        token = status["legacy_recovery_token"]
        before = self.artifact_state()["revision"]
        # FIX-690 3.6: legacy states are parked states without the name —
        # re-entry requires new information (an EVD row suffices).
        self.write_new_evd("EVD-881")
        refused = gb.record_path_switch(
            self.GOAL, path_id="path-2", switch_type="narrow-step",
            idea="Legacy checkpoint recovery path",
            stagnation_evidence="trigger_id=" + token,
            unresolved_findings="Legacy checkpoint unresolved finding",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("parked_recovery_requires_new_information",
                      refused["detail"])
        resumed = gb.record_path_switch(
            self.GOAL, path_id="path-2", switch_type="narrow-step",
            idea="Legacy checkpoint recovery path",
            stagnation_evidence="trigger_id={0} EVD-881".format(token),
            unresolved_findings="Legacy checkpoint unresolved finding",
            governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        recovered = self.artifact_state()
        self.assertEqual("RUNNING", recovered["state"])
        self.assertEqual(before + 1, recovered["revision"])
        self.assertEqual(recovered["revision"],
                         recovered["path_state"]["last_recovery_revision"])

    def test_p1_4_switch_type_reusable_after_accepted_segment(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.switch_with_trigger("path-2", "narrow-step", "First narrow attempt")
        self.approve()
        accepted = self.record(rounds=3, tokens=3_000_000, seconds=30)
        self.assertEqual("continue", accepted["path_review"]["result"])
        self.assertTrue(self.artifact_state()["path_state"]["path_has_accepted"])
        for rounds in (4, 5, 6):
            triggered = self.record(rounds=rounds, tokens=100, seconds=40)
        self.assertEqual("switch_required", triggered["path_review"]["result"])
        reused = self.switch_with_trigger(
            "path-3", "narrow-step", "Second narrow attempt after accepted work")
        self.assertFalse(reused.get("error"), reused)
        self.assertEqual("RUNNING", reused["state"])

    # ── DR3: stagnation changes path without a budget line ─────────────

    def test_dr3_stagnation_triggers_switch_without_budget_line(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.assertEqual("continue", self.record(rounds=2, tokens=100, seconds=11)["path_review"]["result"])
        self.assertEqual("continue", self.record(rounds=3, tokens=100, seconds=12)["path_review"]["result"])
        triggered = self.record(rounds=4, tokens=100, seconds=13)
        self.assertEqual("switch_required", triggered["path_review"]["result"])
        self.assertEqual("stagnation", triggered["path_review"]["reason"])
        self.assertGreaterEqual(triggered["progress_summary"]["no_result_streak"],
                               gb.PATH_STAGNATION_ROUNDS)

    def test_dr3_accepted_path_stagnation_switches_without_empty_path_count(self):
        self.bind()
        self.approve()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=100, seconds=11)
        self.record(rounds=3, tokens=100, seconds=12)
        triggered = self.record(rounds=4, tokens=100, seconds=13)
        self.assertEqual("switch_required", triggered["path_review"]["result"])
        self.assertEqual("stagnation", triggered["path_review"]["reason"])
        state = self.status()["path_state"]
        self.assertEqual(0, state["consecutive_empty_paths"])
        self.assertTrue(state["switch_pending"])
        self.assertEqual([], state["pending_switch"]["advisory_dimensions"])

    def test_dr3_progress_invisible_only_reminds(self):
        self.bind()
        result = self.record(rounds=40, tokens=9_020_000, seconds=40_380)
        self.assertEqual("continue", result["path_review"]["result"])
        self.assertEqual("progress_unavailable_reminder_only",
                         result["path_review"]["reason"])
        self.assertFalse(self.status()["path_state"].get("switch_pending"))
        self.assertFalse(self.status()["path_state"].get("parked"))

    # ── DR4: path records and progress summary ────────────────────────

    def test_dr4_progress_summary_exposes_paths_and_evidence(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=1_500_000, seconds=20)
        self.record(tokens=1_500_000)
        switched = self.switch_with_trigger(
            "path-2", "probe-prototype", "Probe the unknown with a prototype")
        summary = switched["progress_summary"]
        self.assertEqual("path-2", summary["current_path_id"])
        self.assertEqual(["path-1", "path-2"], [item["path_id"] for item in summary["paths"]])
        self.assertIn("trigger_id=", summary["paths"][0]["stagnation_evidence"])
        self.assertEqual(1, summary["refusals"])
        text = gb.render_status_text(self.status())
        for anchor in ("path=", "path_attempt=", "accepted=", "refusals=",
                       "parked=", "handoff=", "round_limit_extensions="):
            self.assertIn(anchor, text)

    # ── DR5: no ask contract and no silent parking of the session ─────

    def test_dr5_switch_and_park_never_emit_ask_contract(self):
        triggered = self.drive_to_parked()
        blob = json.dumps(triggered)
        self.assertNotIn("ask_contract", blob)
        self.assertNotIn("scope_ruling_options", blob)
        self.assertNotIn("ASK_CONTRACT", blob)
        self.assertNotIn("SCOPE_RULING_OPTIONS", blob)

    def test_dr5_handoff_note_only_writes_in_parked_state(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        refused = gb.record_handoff_note(
            self.GOAL, category="要什么", why_user="only the user owns the goal",
            question="Which outcome should the next attempt target?",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"])
        self.drive_to_parked()
        written = gb.record_handoff_note(
            self.GOAL, category="要什么", why_user="only the user owns the goal",
            question="Which outcome should the next attempt target?",
            governance_dir=self.gov)
        self.assertFalse(written.get("error"), written)
        handoff = self.status()["path_state"]["handoff"]
        self.assertEqual("要什么", handoff["needs_user_decision"]["category"])

    # ── DR6: park, handoff and resume ─────────────────────────────────

    def test_dr6_three_empty_paths_park_with_handoff(self):
        parked = self.drive_to_parked()
        self.assertTrue(parked["parked"])
        self.assertTrue(parked["path_review"]["handoff"])
        state = self.status()
        handoff = state["path_state"]["handoff"]
        self.assertEqual(3, len(handoff["tried_paths"]))
        self.assertEqual({"narrow-step", "swap-actor-or-tool",
                          "replan-from-goal"},
                         set(handoff["suggested_switch_types"]))
        self.assertIsNone(handoff["needs_user_decision"])
        self.assertTrue(handoff["trigger_id"])
        self.assertEqual("PARKED", state["state"])
        refused = self.record(rounds=5, tokens=1_500_000, seconds=41)
        self.assertEqual(gb.CODE_GOAL_PARKED, refused["code"])
        plan = goal_planning.plan_goal_candidates(
            self.root, self.GOAL, load_packets=lambda: ({}, ""))
        self.assertEqual("HOLD", plan["state"])
        self.assertIn("path-switch", plan["diagnostics"][0])

    def test_dr6_parked_path_switch_resumes_without_resetting_the_count(self):
        self.drive_to_parked()
        handoff = self.status()["path_state"]["handoff"]
        before = self.artifact_state()
        # FIX-690 3.3: re-entry from PARKED requires new information.
        refused = gb.record_path_switch(
            self.GOAL, path_id="path-4", switch_type="narrow-step",
            idea="Narrow the failing step after the user supplied new facts",
            stagnation_evidence="new user facts trigger_id={0}".format(
                handoff["trigger_id"]),
            unresolved_findings="The failing step is still unresolved",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("parked_recovery_requires_new_information",
                      refused["detail"])
        self.write_new_evd("EVD-882")
        resumed = gb.record_path_switch(
            self.GOAL, path_id="path-4", switch_type="narrow-step",
            idea="Narrow the failing step after the user supplied new facts",
            stagnation_evidence="new user facts EVD-882 trigger_id={0}".format(
                handoff["trigger_id"]),
            unresolved_findings="The failing step is still unresolved",
            governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        artifact = self.artifact_state()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertIsNone(artifact["path_state"]["handoff"])
        self.assertEqual(1, len(artifact["path_state"]["handoff_history"]))
        # FIX-690 3.3: the target-level empty-path count is NOT reset.
        self.assertEqual(before["path_state"]["consecutive_empty_paths"],
                         artifact["path_state"]["consecutive_empty_paths"])
        self.assertEqual(before["revision"] + 1, artifact["revision"])
        self.assertEqual(artifact["revision"],
                         artifact["path_state"]["last_recovery_revision"])

    def test_dr6_menu_exhausted_in_segment_parks_directly(self):
        self.bind()
        self.make_visible()
        with mock.patch.object(gb, "PATH_PARK_AFTER_EMPTY_PATHS", 10):
            self.record(rounds=1, tokens=100, seconds=10)
            self.record(rounds=2, tokens=100, seconds=10)
            self.record(rounds=3, tokens=100, seconds=10)
            self.record(rounds=4, tokens=100, seconds=10)
            types = [item["id"] for item in gb.SWITCH_MENU]
            round_number = 4
            for index, switch_type in enumerate(types, start=2):
                self.switch_with_trigger("path-{0}".format(index), switch_type,
                                         "Path idea number {0}".format(index))
                for _ in range(3):
                    round_number += 1
                    parked = self.record(rounds=round_number, tokens=100, seconds=10)
        self.assertEqual("parked", parked["path_review"]["result"], parked)
        self.assertEqual([], parked["path_review"]["handoff"]["suggested_switch_types"])

    # ── DR7: machine shape checks ─────────────────────────────────────

    def test_dr7_path_switch_validation_rejects_shape_violations(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(tokens=1_500_000)
        token = self.status()["path_state"]["pending_switch"]["trigger_id"]
        cases = [
            dict(path_id="path-1", switch_type="narrow-step",
                 idea="Duplicate path id", stagnation_evidence="trigger_id=" + token),
            dict(path_id="path-9", switch_type="narrow-step",
                 idea="   ", stagnation_evidence="trigger_id=" + token),
            dict(path_id="path-10", switch_type="not-a-menu-id",
                 idea="Unknown type", stagnation_evidence="trigger_id=" + token),
            dict(path_id="path-11", switch_type="narrow-step",
                 idea="Missing token", stagnation_evidence="no token"),
            dict(path_id="path-12", switch_type="narrow-step",
                 idea="Missing unresolved findings",
                 stagnation_evidence="trigger_id=" + token,
                 unresolved_findings=""),
            dict(path_id="path-13", switch_type="narrow-step",
                 idea="Unresolved equals idea",
                 stagnation_evidence="trigger_id=" + token,
                 unresolved_findings="Unresolved equals idea"),
        ]
        # FIX-690 2.1 (DEC-592 (1), P11): unresolved_findings is mandatory.
        for case in cases:
            with self.subTest(case=case):
                refused = gb.record_path_switch(self.GOAL, governance_dir=self.gov, **case)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"])
        first = self.switch_with_trigger("path-2", "narrow-step", "First distinct idea")
        self.assertFalse(first.get("error"), first)
        self.assertEqual(["path-1"],
                         first["path_state"]["paths"][1]["attempted_paths"])
        self.assertEqual("Repeated failing assertion in the reviewed step",
                         first["path_state"]["paths"][1]["unresolved_findings"])
        self.record(rounds=2, tokens=3_000_000)
        duplicate_type = self.switch_with_trigger("path-3", "narrow-step", "Second distinct idea")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, duplicate_type["code"])
        duplicate_idea = self.switch_with_trigger(
            "path-3", "probe-prototype", "  first   DISTINCT idea ")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, duplicate_idea["code"])

    def test_dr7_tree_tail_pending_blocks_path_switch_until_settled(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(tokens=1_500_000)
        artifact = self.artifact_state()
        artifact["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "PENDING",
            "dimensions": ["tokens"],
            "observation": {"sessions": 1, "open_steps": 0,
                            "missing_sessions": 0, "missing_usage": 0,
                            "flush_failures": 0},
        }
        artifact["native_dsh"] = {"session_id": "unit-session", "revision": 1,
                                  "profile_sha256": "0" * 64}
        (self.gov / "goal-bridge" / (self.GOAL + ".json")).write_text(
            json.dumps(artifact), encoding="utf-8")
        refused = self.switch_with_trigger("path-2", "narrow-step", "Try a narrower step")
        self.assertEqual(gb.CODE_TREE_TAIL_PENDING, refused["code"])
        artifact = self.artifact_state()
        artifact["tree_stop"]["status"] = "SETTLED"
        (self.gov / "goal-bridge" / (self.GOAL + ".json")).write_text(
            json.dumps(artifact), encoding="utf-8")
        accepted = self.switch_with_trigger("path-2", "narrow-step", "Try a narrower step")
        self.assertFalse(accepted.get("error"), accepted)

    # ── P2-3: rollback switch restores baseline checkpoint/ruling/judge ──

    def test_p2_3_disabled_switch_checkpoint_and_ruling_baseline(self):
        self.bind()
        self.record(rounds=1, tokens=100, seconds=10)
        with mock_env(gb.DISABLE_ENV_VAR, "off"):
            first = gb.write_checkpoint(
                self.GOAL, task_ref="off-task", governance_dir=self.gov)
            self.assertFalse(first.get("error"), first)
            self.assertEqual("CHECKPOINTED", first["state"])
            self.assertTrue(first["ask_contract"]["must_ask"])
            self.assertEqual("reduce-scope",
                             first["scope_ruling_options"][0]["id"])
            second = gb.write_checkpoint(self.GOAL, governance_dir=self.gov)
            self.assertFalse(second.get("error"), second)
            self.assertEqual("CHECKPOINTED", second["state"])
            ruling = gb.record_ruling(
                self.GOAL, decision="abort", governance_dir=self.gov)
            self.assertFalse(ruling.get("error"), ruling)
            self.assertEqual("BLOCKED", ruling["state"])
            self.assertFalse(ruling["rules_version_changed"])

    def test_p2_3_judge_exit_code_honors_switch(self):
        cases = (("off", 2), ("on", 0))
        for value, expected in cases:
            with self.subTest(value=value), mock_env(gb.DISABLE_ENV_VAR, value):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = gb.main(["goal-bridge", "--action", "judge",
                                    "--rounds", "999"])
                self.assertEqual(expected, code)

    # ── P2-4: legacy source inference and disclosure markers ───────────

    def test_p2_4_legacy_source_infers_historical_user_limit(self):
        self.bind()
        self.record(rounds=1, tokens=100, seconds=10)
        path = self.gov / "goal-bridge" / (self.GOAL + ".json")
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["budget_config"]["tokens"] = {
            "limit": 3_000_000, "warn_ratio": 0.6, "danger_ratio": 1.5}
        artifact.pop("source", None)
        artifact["scope_ruling"] = {
            "decision": "abort", "authorized_by": "", "decided_at": "now",
            "new_limits": {}}
        artifact["scope_ruling_history"] = [{
            "decision": "extend-budget", "authorized_by": "user",
            "decided_at": "before-abort", "new_limits": {"tokens": 3_000_000}}]
        path.write_text(json.dumps(artifact), encoding="utf-8")
        selected = self.status()
        self.assertEqual("user", selected["zones"]["tokens"]["source"])
        self.assertEqual(3_000_000, selected["zones"]["tokens"]["limit"])
        self.assertIn("disclosures", selected)
        recorded = self.record(rounds=2, tokens=200, seconds=10)
        self.assertIn("disclosures", recorded)
        self.assertNotIn("disclosure", recorded)
        self.assertIn("disclosures", recorded["path_review"])

    def test_p2_4_legacy_limit_and_unmeasured_disclosures(self):
        self.bind()
        self.record(rounds=1, tokens=100, seconds=10)
        path = self.gov / "goal-bridge" / (self.GOAL + ".json")
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["budget_config"]["tokens"] = {
            "limit": 3_000_000, "warn_ratio": 0.6, "danger_ratio": 1.5}
        artifact.pop("source", None)
        artifact["scope_ruling"] = None
        path.write_text(json.dumps(artifact), encoding="utf-8")
        status = self.status()
        blob = json.dumps(status)
        self.assertIn("LEGACY_LIMIT_UNVERIFIED", blob)
        self.assertEqual("user", status["zones"]["tokens"]["source"])

        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["budget_config"]["tokens"]["source"] = "user"
        artifact["budget_config"]["tokens"]["danger_ratio"] = 1.0
        artifact["budget_consumption"].pop("tokens", None)
        artifact.get("usage_source", {}).pop("tokens", None)
        path.write_text(json.dumps(artifact), encoding="utf-8")
        blob = json.dumps(self.status())
        self.assertIn("USER_LIMIT_UNMEASURED:tokens", blob)
        self.assertIn("MEASUREMENT_SOURCE_UNAVAILABLE", blob)

    # ── P3-10/P3-11: abort disclosure and handoff evidence ─────────────

    def test_p3_10_abort_rules_version_response_matches_disk(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(rounds=2, tokens=1_500_000, seconds=20)
        blocked = gb.record_ruling(
            self.GOAL, decision="abort", rules_version="999.0.0-future",
            governance_dir=self.gov)
        self.assertTrue(blocked["rules_version_changed"])
        artifact = self.artifact_state()
        self.assertEqual("999.0.0-future", artifact["rules_version"])
        self.assertTrue([
            row for row in artifact["transition_history"]
            if row.get("rules_version_changed")])

    def test_p3_11_handoff_evidence_has_gate_and_delivery_refs(self):
        self.drive_to_parked()
        evidence = self.status()["path_state"]["handoff"]["evidence"]
        self.assertIn("gate_events", evidence)
        self.assertIn("delivery_receipt", evidence)
        self.assertIn("progress_watermark", evidence)
        self.assertIn("path", evidence["delivery_receipt"])

    def test_p3_gate_events_are_limited_to_progress_scope(self):
        self.bind()
        self.make_visible()
        data = self.runtime()
        data["flow_units"].append({
            "flow_unit_id": "outsider", "task_id": "OTHER",
            "runtime_status": "active", "dependencies": [],
            "gate_history": [{
                "gate": "G9", "tier": "middle", "iteration": 1,
                "result": "APPROVED", "decision": "advance",
                "actor": "reviewer", "cas_version": 0,
                "evidence_ref": "outsider.log"}],
            "gate_state": {"gate_id": "G9", "status": "pending",
                           "last_result": "APPROVED"},
            "loop_state": {"last_gate_result": "APPROVED"},
        })
        self.runtime_write(data)
        self.drive_to_parked()
        evidence = self.status()["path_state"]["handoff"]["evidence"]
        self.assertNotIn("outsider", json.dumps(evidence["gate_events"]))

    def test_p3_unbound_user_limit_uses_measured_usage(self):
        config = json.loads(json.dumps(gb.DEFAULT_BUDGET_CONFIG))
        config["tokens"].update({"limit": 1_000_000, "source": "user",
                                 "danger_ratio": 1.0})
        recorded = self.record(rounds=1, tokens=100, seconds=10, config=config)
        self.assertFalse(recorded.get("error"), recorded)
        blob = json.dumps(self.status())
        self.assertNotIn("USER_LIMIT_UNMEASURED:tokens", blob)

    def test_p3_malformed_ruling_history_returns_structured_error(self):
        self.bind()
        self.record(rounds=1, tokens=100, seconds=10)
        path = self.gov / "goal-bridge" / (self.GOAL + ".json")
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["scope_ruling_history"] = [{"new_limits": "not-a-dict"}]
        path.write_text(json.dumps(artifact), encoding="utf-8")
        status = self.status()
        self.assertTrue(status.get("error"), status)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, status["code"])

    # ── DR8: rollback switch and legacy records ───────────────────────

    def test_dr8_disabled_bridge_actions_write_nothing(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        self.record(tokens=1_500_000)
        before = (self.gov / "goal-bridge" / (self.GOAL + ".json")).read_bytes()
        with mock_env(gb.DISABLE_ENV_VAR, "off"):
            switched = gb.record_path_switch(
                self.GOAL, path_id="path-2", switch_type="narrow-step",
                idea="Disabled attempt", stagnation_evidence="trigger_id=x",
                governance_dir=self.gov)
            noted = gb.record_handoff_note(
                self.GOAL, category="要什么", why_user="user", question="question",
                governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, switched["code"])
        self.assertTrue(switched["gate_disabled"])
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, noted["code"])
        self.assertTrue(noted["gate_disabled"])
        self.assertEqual(before, (self.gov / "goal-bridge" / (self.GOAL + ".json")).read_bytes())

    def test_dr8_legacy_draining_record_recovers_without_user_authorization(self):
        self.bind()
        self.make_visible()
        self.record(rounds=1, tokens=100, seconds=10)
        artifact = self.artifact_state()
        artifact["state"] = "DRAINING"
        artifact.pop("path_state", None)
        (self.gov / "goal-bridge" / (self.GOAL + ".json")).write_text(
            json.dumps(artifact), encoding="utf-8")
        status = self.status()
        token = status["legacy_recovery_token"]
        self.assertEqual("recovery:DRAINING:{0}:{1}".format(self.GOAL, artifact["revision"]), token)
        # FIX-690 3.6: legacy states require new information, not a user
        # authorization (an EVD row suffices).
        self.write_new_evd("EVD-883")
        resumed = gb.record_path_switch(
            self.GOAL, path_id="path-2", switch_type="narrow-step",
            idea="Legacy recovery path",
            stagnation_evidence="trigger_id={0} EVD-883".format(token),
            unresolved_findings="Legacy DRAINING unresolved finding",
            governance_dir=self.gov)
        self.assertFalse(resumed.get("error"), resumed)
        recovered = self.artifact_state()
        self.assertEqual("RUNNING", recovered["state"])
        self.assertEqual(recovered["revision"],
                         recovered["path_state"]["last_recovery_revision"])


class DocumentationGuardTests(unittest.TestCase):
    def test_protocol_has_stagnation_switch_section_after_m58(self):
        text = _PROTOCOL.read_text(encoding="utf-8")
        heading = "### 停滞换路径（FIX-688，DEC-587）"
        self.assertIn(heading, text)
        self.assertLess(text.index("### M5.8"), text.index(heading))
        self.assertLess(text.index(heading), text.index("## M6."))
        section = text[text.index(heading):text.index("## M6.")]
        for anchor in ("path-switch", "PARKED", "trigger_id", "不停会话",
                       "不扣留协调者会话", "同一会话"):
            self.assertIn(anchor, section)

    def test_protocol_question_sheet_drops_contract_10_ruling(self):
        text = _PROTOCOL.read_text(encoding="utf-8")
        question = next(line for line in text.splitlines()
                        if line.startswith("**提问单**"))
        self.assertNotIn("与关键行为契约第 10 条的范围裁决", question)
        self.assertIn("M7.4 第 4 步的交付物审查确认", question)
        self.assertNotIn("goal-bridge 的 CHECKPOINTED 按关键行为契约第 10 条",
                         text)
        self.assertIn("goal-bridge 的预算到线与打转按关键行为契约第 10 条",
                      text)
        step_six = next(line for line in text.splitlines()
                        if line.startswith("6. **回父目标；静止点导航**"))
        self.assertNotIn("关键行为契约第 10 条的范围裁决", step_six)
        self.assertIn("关键行为契约第 10 条的换路径不是用户裁决", step_six)

    def test_contract_details_10_pins_path_switch_semantics(self):
        text = _DETAILS.read_text(encoding="utf-8")
        self.assertIn("goal 预算与停滞是换路径的触发点", text)
        for anchor in ("path-switch", "PARKED", "trigger_id",
                       "不扣留会话", "会话继续其他工作"):
            self.assertIn(anchor, text)

    def test_readme_and_version_plan_guard_path_switch_session(self):
        readme = (_REPO_ROOT / "adapters/dsh/README.md").read_text(encoding="utf-8")
        for anchor in ("不扣留协调者会话", "同一会话", "path-switch",
                       "tree_tail_pending", "GOAL_RECOVERY_API_UNAVAILABLE"):
            self.assertIn(anchor, readme)
        plan = (_REPO_ROOT / "docs/release/version-plan-0.103.4.md").read_text(encoding="utf-8")
        for anchor in ("登记人", "path-switch", "会话内",
                       "coordinator-session"):
            self.assertIn(anchor, plan)


if __name__ == "__main__":
    unittest.main()
