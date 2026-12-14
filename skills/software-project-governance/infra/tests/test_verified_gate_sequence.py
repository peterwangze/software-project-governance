"""A gap in reviewer numbering needs proof of consecutive gate approvals."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from checks import review_domain as reviews
from governance_readers import health_snapshot
import loop_engine
import loop_workflow
from review_record import write_review_record


class VerifiedGateSequenceTests(unittest.TestCase):
    task = "SPEC-944"
    unit = "design-check"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gov = self.root / ".governance"
        self.runtime = loop_workflow.runtime_path(self.root)
        sources = reviews.ReviewSources()
        sources.governance_dir = lambda: self.gov
        binding = patch.object(reviews, "_sources", sources)
        binding.start()
        self.addCleanup(binding.stop)

    def start(self, gate="G2", tier="setup"):
        loop_workflow.start(self.root, unit_id=self.unit, task=self.task, tier=tier, gate=gate,
                            goal="Review the design", acceptance="Receipt identifies result")
        self.plan()

    def plan(self, status="✅ 完成 (2026-11-30)"):
        (self.gov / "plan-tracker.md").write_text(
            "# Plan\n\n### 优先级一览\n\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "|--------|----|------|------|---------|---------|------|\n"
            f"| **P1** | {self.task} | 检查 | — | 1.0.0 | review | {status} |\n",
            encoding="utf-8")

    def record(self, rnd, gate=None, verdict="APPROVED_WITH_NOTES", reviewer="Independent Reviewer"):
        report = self.root / f"report-{rnd}-{reviewer}.md"
        report.write_text(f"Checked the acceptance criteria.\n**审查结论**: **{verdict}**\n"
                          "unresolved_blockers=0\n", encoding="utf-8")
        receipt = write_review_record(
            root=self.root, task_id=self.task, unit_id=self.unit, gate_id=gate, round_n=rnd,
            result=verdict, reviewer=reviewer, report_path=report.name,
            require_loop=True, record_only=not gate)
        self.assertNotIn("error", receipt)
        if gate:
            self.assertTrue(receipt["wiring"]["wired"], receipt)
        return report

    def check(self):
        with health_snapshot():
            return reviews.check_review_closure(routing_table={})

    def assert_gap(self):
        result = self.check()
        self.assertEqual("FAIL", result["verdict"], result)
        self.assertIn(("V2", self.task), [(v["rule"], v["task_id"]) for v in result["violations"]])
        self.assertFalse([w for w in result["warnings"] if w["rule"] == "V2"], result)

    def test_verified_gap_after_multi_reviewer_observations_is_read_only(self):
        self.start()
        first = self.record(0, verdict="NEEDS_CHANGE")
        self.record(0, reviewer="Requirement Reviewer")
        self.record(1)
        self.record(1, reviewer="Requirement Reviewer")
        self.record(1, verdict="NEEDS_CHANGE", reviewer="Design Reviewer")
        self.record(2)
        self.record(2, reviewer="Design Reviewer")
        self.record(2, reviewer="Code Reviewer")
        entry = self.record(3, "G2", reviewer="Requirement Reviewer")
        left = self.record(4, "G3", reviewer="Tech Reviewer")
        right = self.record(6, "G4", reviewer="Design Reviewer")

        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        before = snapshot()
        result = self.check()
        self.assertEqual(before, snapshot())
        self.assertEqual("WARN", result["verdict"], result)
        warning, = [w for w in result["warnings"] if w["rule"] == "V2"]
        for token in ("R[5]", "G3", "G4", "R4", "R6", self.unit, "verified", "closure basis: live"):
            self.assertIn(token, warning["reason"])
        # Every attempt matters, even before the boundary. Rehash original reports.
        for report in (first, entry, left, right):
            with self.subTest(report=report.name):
                report.write_bytes(before[report] + b"changed")
                self.assert_gap()
                report.write_bytes(before[report])
        entry.unlink()
        self.assert_gap()
        entry.write_bytes(before[entry])
        (self.gov / f"review-{self.task}-R4.md").unlink()
        self.assert_gap()

    def test_completed_unit_and_completed_task_are_both_required(self):
        self.start()
        self.record(0, "G2")
        self.record(2, "G3")
        self.assert_gap()
        self.record(3, "G4")
        self.plan("⏳ 进行中")
        self.assert_gap()
        self.plan()
        self.assertEqual("WARN", self.check()["verdict"])

    def test_registered_adjacency_and_terminal_exit_are_required(self):
        self.start()
        self.record(0, "G2", "APPROVED")
        self.record(2, "G3", "APPROVED")
        self.record(4, "G4", "APPROVED")
        result = self.check()
        self.assertEqual("WARN", result["verdict"], result)
        self.assertIn("R[1, 3]", result["warnings"][0]["reason"])
        registry, issues = loop_engine.load_loop_registry()
        self.assertFalse(issues)
        for path in (["G2", "G4"], ["G2", "G3", "G4", "G1"]):
            with self.subTest(path=path):
                changed = deepcopy(registry)
                changed["iteration_paths"]["setup"] = path
                with patch.object(loop_engine, "load_loop_registry", return_value=(changed, [])):
                    self.assert_gap()
        loop_workflow.start(self.root, unit_id="sibling", task=self.task, tier="setup",
                            goal="Check another design", acceptance="Receipt identifies result")
        self.assert_gap()

    def test_registry_path_and_original_actor_are_required(self):
        self.start()
        self.record(0, "G2")
        self.record(1, "G3")
        self.record(3, "G4")
        clean = json.loads(self.runtime.read_bytes())
        for key, bad in (("actor", "Wrong Reviewer"), ("tier", "outer"), ("decision", "exit"),
                         ("result", "APPROVED"), ("gate", "G4"), ("iteration", 1),
                         ("evidence_ref", "review-OTHER-100-R0.md")):
            with self.subTest(field=key):
                state = deepcopy(clean)
                state["flow_units"][0]["gate_history"][0][key] = bad
                self.runtime.write_text(json.dumps(state), encoding="utf-8")
                self.assert_gap()
        clean["flow_units"][0]["entry_gate"] = "G3"
        self.runtime.write_text(json.dumps(clean), encoding="utf-8")
        self.assert_gap()
        self.runtime.write_bytes(b"{")
        self.assert_gap()

    def test_same_gate_rework_gap_is_never_a_transition(self):
        self.start("G6", "inner")
        self.record(0, "G6", "NEEDS_CHANGE")
        self.record(2, "G6", "APPROVED")
        self.assert_gap()

    def test_unresolved_obligation_prevents_downgrade(self):
        self.start("G3")
        self.record(0, verdict="NEEDS_CHANGE")
        self.record(1, "G3")
        self.record(3, "G4")
        self.assert_gap()

    def test_real_gap_before_first_gate_is_not_explained_by_later_advance(self):
        self.start("G3")
        self.record(0)
        self.record(2, "G3")
        self.record(4, "G4")
        self.assert_gap()

    def test_conflicting_observation_or_legacy_contribution_blocks_proof(self):
        self.start("G3")
        self.record(0, "G3")
        self.record(2, "G4")
        self.assertEqual("WARN", self.check()["verdict"])
        mixed = self.gov / f"review-{self.task}-R2-other.md"
        mixed.write_text("审查结论：**NEEDS_CHANGE**\n", encoding="utf-8")
        self.assert_gap()
        mixed.unlink()
        self.record(2, reviewer="Other Reviewer")
        self.assert_gap()

    def test_explicit_input_cannot_supply_its_own_gate_proof(self):
        self.start("G3")
        self.record(0, "G3")
        self.record(2, "G4")
        entries = reviews._collect_live_review_sequences_full()[2]
        with patch.object(loop_workflow, "_payload", side_effect=AssertionError("unexpected live read")):
            result = reviews.check_review_closure(review_sequence=entries,
                plan_tracker_completed={self.task: True}, routing_table={})
        self.assertEqual(["V2"], [v["rule"] for v in result["violations"]])


if __name__ == "__main__":
    unittest.main()
