"""A fuse decision uses the same two questions that the public register accepts."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import loop_engine
import loop_gate_processor
from question_shapes import build_sheet
from tests.test_loop_paro_engine import _active_loop_state, _valid_gate_state, _valid_payload, _valid_unit, _write_payload


class FuseQuestionSheetTests(unittest.TestCase):
    def test_real_gate_uses_the_runtime_title_and_printable_fallback(self):
        unit_id = "invoice"
        for title, display in (("  结算页重构  ", "结算页重构"), (None, "")):
            with self.subTest(title=title), tempfile.TemporaryDirectory() as project:
                unit = _valid_unit(unit_id=unit_id, runtime_status="active",
                                   loop_state=_active_loop_state(agent_phase="reflect", loop_count=4,
                                                                 cas_version=2, last_gate_result="NEEDS_CHANGE",
                                                                 tier="inner", max_rounds=3),
                                   gate_state=_valid_gate_state(status="failed", last_result="NEEDS_CHANGE"))
                if title is None:
                    unit.pop("title")
                else:
                    unit["title"] = title
                path = _write_payload(project, _valid_payload(units=[unit]))
                outcome = loop_gate_processor.process_gate_result(
                    unit_id, "G6", "NEEDS_CHANGE", evidence_ref="review-Rfinal.md", actor="reviewer",
                    runtime_file=path, verified_native_review=True)
                self.assertTrue(outcome.success, outcome.reason)
                self.assertTrue(outcome.fuse_tripped)
                refs = {"flow_unit_id": unit_id, "tier": "inner", "round": 5,
                        "max_rounds": 3, "last_result": "NEEDS_CHANGE"}
                why_user = {
                    "1": {
                        "criterion": "what",
                        "consequence": "您决定这项工作按您的方向改、拆小重做、降级收下还是撤回，影响能否交付以及还要投入多少时间。",
                    },
                    "2": {
                        "criterion": "risk",
                        "consequence": "接受降级会在没有独立审查通过记录的情况下收下改动，影响交付质量记录；不接受则继续返工。",
                    },
                }
                expected = build_sheet("F-02", display_name=display, refs=refs, why_user=why_user)
                self.assertEqual(outcome.escalation_payload, expected)
                self.assertEqual(json.loads(path.read_bytes())["flow_units"][0]["runtime_status"], "blocked")
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
                     "--project-root", project, "question-batch", "new"],
                    input=json.dumps(expected, ensure_ascii=False).encode("utf-8"), capture_output=True)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual(json.loads(result.stdout)["item"]["questions"], expected["questions"])

    def test_loop_modules_are_standalone_in_isolated_python(self):
        for module in ("loop_engine", "loop_gate_processor"):
            with self.subTest(module=module):
                program = f"import sys; sys.path.insert(0, '.'); import {module}; print('verify_workflow' in sys.modules)"
                result = subprocess.run([sys.executable, "-I", "-B", "-c", program],
                                        cwd=INFRA, capture_output=True, check=True)
                self.assertEqual(result.stdout.strip(), b"False")
