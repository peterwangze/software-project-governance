"""FEAT-153 / D7 — ``dispatch check``: pre-dispatch work-order / signer check.

Positive and negative cases for work-order types, gate sign-off roles (single
authority: loop-engineering-registry reviewer_gates), R2+ delta scope default,
fresh-agent re-review rule, minimal injection surface and the E8 registration
block; plus the CLI exit contract and Python 3.9 syntax guard.

Run:
    python -m unittest skills/software-project-governance/infra/tests/test_dispatch_check.py -v
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import dispatch_check as dc  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


class DispatchCheckTests(unittest.TestCase):
    def _check(self, **kwargs):
        return dc.evaluate_dispatch(_REPO_ROOT, **kwargs)

    # ── positive gates ─────────────────────────────────────────────────
    def test_g2_requirement_reviewer_is_the_signer(self):
        payload = self._check(workorder_type="review", role="requirement-reviewer",
                              gate="G2")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["gate_check"], "ok")
        self.assertEqual(payload["signable_roles"], ["requirement-reviewer"])
        self.assertEqual(payload["registration"]["review_scope"], "full")
        self.assertFalse(payload["registration"]["is_rereview"])
        self.assertEqual(payload["warnings"], [])

    def test_g6_code_reviewer_passes(self):
        payload = self._check(workorder_type="review", role="Code Reviewer",
                              gate="G6")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["role_normalized"], "code-reviewer")

    def test_g3_accepts_both_design_and_tech_reviewers(self):
        for role in ("design-reviewer", "tech-reviewer", "Design Reviewer"):
            with self.subTest(role=role):
                payload = self._check(workorder_type="review", role=role, gate="G3")
                self.assertEqual(payload["status"], "ok", payload)
                self.assertEqual(payload["signable_roles"],
                                 ["design-reviewer", "tech-reviewer"])

    def test_gate_only_invocation_infers_review_type(self):
        payload = self._check(role="test-reviewer", gate="G7")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["workorder_type"], "review")

    def test_review_without_gate_accepts_registered_reviewer_role(self):
        payload = self._check(workorder_type="review", role="release-reviewer")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["gate_check"], "not_requested")
        self.assertEqual(len(payload["warnings"]), 1)
        self.assertEqual(payload["warnings"][0]["kind"], "review_without_gate")
        self.assertEqual(
            payload["warnings"][0]["message"],
            "review work order without --gate: gate-role mapping not verified")

    def test_non_review_type_allows_declared_roles(self):
        for order_type, role in (("implementation", "developer"),
                                 ("implementation", "governance-developer"),
                                 ("research", "analyst"),
                                 ("test", "qa"),
                                 ("release", "release"),
                                 ("exploration", "architect")):
            with self.subTest(order_type=order_type, role=role):
                payload = self._check(workorder_type=order_type, role=role)
                self.assertEqual(payload["status"], "ok", payload)
                self.assertEqual(payload["workorder_type"], order_type)

    def test_chinese_aliases_are_accepted(self):
        payload = self._check(workorder_type="审查", role="requirement-reviewer",
                              gate="G2")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["workorder_type"], "review")

    # ── negative gates / misdispatch ───────────────────────────────────
    def test_g2_design_reviewer_is_rejected_with_expected_roles_and_remedy(self):
        payload = self._check(workorder_type="review", role="design-reviewer",
                              gate="G2")
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["gate_check"], "mismatch")
        self.assertEqual(payload["signable_roles"], ["requirement-reviewer"])
        self.assertTrue(any(i.get("kind") == "misdispatched_gate_role"
                            for i in payload["issues"]))
        issue = payload["issues"][0]
        self.assertEqual(issue["expected_roles"], ["requirement-reviewer"])
        self.assertIn("requirement-reviewer", payload["remedy"])
        self.assertIsNone(payload["registration"])

    def test_non_reviewer_role_on_review_order_is_rejected(self):
        payload = self._check(workorder_type="review", role="developer", gate="G6")
        self.assertEqual(payload["status"], "rejected")
        self.assertTrue(any(i.get("kind") == "role_not_reviewer"
                            for i in payload["issues"]))

    def test_reviewer_role_on_non_review_order_is_rejected(self):
        payload = self._check(workorder_type="implementation", role="design-reviewer")
        self.assertEqual(payload["status"], "rejected")
        self.assertTrue(any(i.get("kind") == "reviewer_role_on_non_review_order"
                            for i in payload["issues"]))

    def test_role_not_allowed_for_type_is_rejected(self):
        payload = self._check(workorder_type="research", role="developer")
        self.assertEqual(payload["status"], "rejected")
        self.assertTrue(any(i.get("kind") == "role_not_allowed_for_type"
                            for i in payload["issues"]))

    def test_unknown_type_gate_role_are_rejected_fail_closed(self):
        self.assertEqual(self._check(workorder_type="mystery", role="developer")["status"],
                         "rejected")
        self.assertEqual(self._check(workorder_type="review", role="code-reviewer",
                                     gate="G99")["status"], "rejected")
        self.assertEqual(self._check(workorder_type="implementation", role="nobody")["status"],
                         "rejected")
        self.assertEqual(self._check(workorder_type="", role="developer")["status"],
                         "rejected")

    # ── re-review defaults / fresh agent / injection / E8 registration ──
    def test_review_scope_defaults_delta_from_round_2(self):
        rounds = {0: "full", 1: "full", 2: "delta", 3: "delta"}
        for round_n, expected in rounds.items():
            with self.subTest(round_n=round_n):
                payload = self._check(workorder_type="review",
                                      role="code-reviewer", gate="G6",
                                      review_round=round_n)
                self.assertEqual(payload["status"], "ok")
                self.assertEqual(payload["registration"]["review_scope"], expected)
                self.assertEqual(payload["registration"]["review_scope_source"],
                                 "default")
                self.assertEqual(payload["registration"]["is_rereview"],
                                 round_n >= 1)

    def test_explicit_full_overrides_delta_default_at_round_2(self):
        payload = self._check(workorder_type="review", role="code-reviewer",
                              gate="G6", review_round=2, review_scope="full")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["registration"]["review_scope"], "full")
        self.assertEqual(payload["registration"]["review_scope_source"], "explicit")

    def test_rereview_agent_continuation_is_rejected(self):
        payload = self._check(workorder_type="review", role="code-reviewer",
                              gate="G6", review_round=1, agent_mode="continue")
        self.assertEqual(payload["status"], "rejected")
        self.assertTrue(any(i.get("kind") == "rereview_reuses_agent"
                            for i in payload["issues"]))
        self.assertIn("new", payload["remedy"])

    def test_minimal_injection_surface_accepts_allowed_items(self):
        payload = self._check(
            workorder_type="review", role="code-reviewer", gate="G6",
            review_round=2,
            injection="role_definition,task_skill,file_pointer,acceptance,prev_report,fix_diff")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["injection_check"], "ok")
        self.assertIn("prev_report", payload["registration"]["injection_surface"])

    def test_inline_injection_items_are_rejected(self):
        for item in ("inline_material", "full_ledger", "whole_document",
                     "full_context", "full_report", "mystery_item"):
            with self.subTest(item=item):
                payload = self._check(
                    workorder_type="review", role="code-reviewer", gate="G6",
                    injection="file_pointer,%s" % item)
                self.assertEqual(payload["status"], "rejected", payload)
                self.assertEqual(payload["injection_check"], "rejected")
                self.assertTrue(any(i.get("kind") == "injection_surface_not_minimal"
                                    for i in payload["issues"]))

    def test_registration_block_carries_e8_fields_and_return_budget(self):
        payload = self._check(workorder_type="review", role="code-reviewer",
                              gate="G6", review_round=2,
                              injection="file_pointer,acceptance,prev_report,fix_diff")
        reg = payload["registration"]
        self.assertEqual(reg["workorder_type"], "review")
        self.assertEqual(reg["role"], "code-reviewer")
        self.assertEqual(reg["gate"], "G6")
        self.assertTrue(reg["is_rereview"])
        self.assertEqual(reg["review_round"], 2)
        self.assertEqual(reg["review_scope"], "delta")
        self.assertTrue(reg["new_agent"])
        self.assertEqual(reg["return_summary_tokens"], [1000, 2000])
        self.assertEqual(reg["backlinks_required"], ["artifacts", "receipt_id"])
        self.assertIsNone(reg["tokens"])
        self.assertIsNone(reg["tool_uses"])
        self.assertIsNone(reg["duration_s"])

    def test_policy_is_loaded_not_hardcoded_against_a_temp_root(self):
        """The signer map comes from the loop registry, not a second copy."""
        with tempfile.TemporaryDirectory(prefix="spg-dispatch-") as td:
            root = Path(td)
            src_core = _REPO_ROOT / "skills/software-project-governance/core"
            dst_core = root / "skills/software-project-governance/core"
            dst_core.mkdir(parents=True)
            shutil.copy(str(src_core / "dispatch-policy.json"),
                        str(dst_core / "dispatch-policy.json"))
            registry = json.loads((src_core / "loop-engineering-registry.json").read_text(encoding="utf-8"))
            registry["reviewer_gates"] = {"code reviewer": ["G2"]}
            (dst_core / "loop-engineering-registry.json").write_text(
                json.dumps(registry, ensure_ascii=False), encoding="utf-8")
            agents = root / "agents"
            agents.mkdir()
            for name in ("developer", "design-reviewer", "code-reviewer"):
                (agents / ("%s.md" % name)).write_text("---\nname: x\n---\n",
                                                       encoding="utf-8")
            ok = dc.evaluate_dispatch(root, workorder_type="review",
                                      role="code-reviewer", gate="G2")
            bad = dc.evaluate_dispatch(root, workorder_type="review",
                                       role="requirement-reviewer", gate="G2")
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["signable_roles"], ["code-reviewer"])
        self.assertEqual(bad["status"], "rejected")


class D7ContractSurfaceTests(unittest.TestCase):
    """Pins the D7 protocol/template/card surfaces the machine checks rely on."""

    def test_template_carries_the_delta_default_and_return_budget(self):
        template = (_REPO_ROOT / "skills/software-project-governance/references/"
                     "agent-dispatch-template.md").read_text(encoding="utf-8")
        for required in ("第二轮起复审默认 `--scope delta`", "修复 diff、前轮报告、验收标准",
                         "1,000–2,000 tok", "产物路径与回执编号回链", "大输出落盘传指针",
                         "dispatch check", "registration", "{return_budget}",
                         "审查工单 MUST 带 `--gate`", "尽量带 `--injection`",
                         "未带 gate 输出 `warnings`"):
            self.assertIn(required, template, required)

    def test_behavior_protocol_m7_6c_and_m4_2_rules_exist(self):
        protocol = (_REPO_ROOT / "skills/software-project-governance/references/"
                    "behavior-protocol.md").read_text(encoding="utf-8")
        self.assertIn("### M7.6c 工单字段、复审默认增量与回传预算", protocol)
        self.assertIn("第二轮起（round ≥ 2）复审默认 `--scope delta`", protocol)
        self.assertIn("1,000–2,000 tok", protocol)
        self.assertIn("一屏指针页（MUST）", protocol)
        self.assertIn("≤50 行", protocol)
        self.assertIn("审查工单 MUST 带 `--gate`", protocol)
        self.assertIn("尽量带 `--injection`", protocol)
        self.assertIn("gate-role mapping not verified", protocol)

    def test_generated_cards_exist_and_are_within_budget(self):
        index_path = (_REPO_ROOT / "skills/software-project-governance/core/cards/index.json")
        if not index_path.is_file():
            self.skipTest("cards not generated")
        index = json.loads(index_path.read_text(encoding="utf-8"))
        by_id = {entry["id"]: entry for entry in index["cards"]}
        for card_id in ("m7-6c", "m4-2", "m5-8", "m7-4-3", "tool-062", "tool-063"):
            self.assertIn(card_id, by_id, card_id)
            self.assertLessEqual(by_id[card_id]["tokens"], index["budget_tokens"])
        self.assertIn("dispatch check", (_REPO_ROOT / by_id["m7-6c"]["path"]).read_text(encoding="utf-8"))

    def test_dispatch_policy_does_not_duplicate_the_reviewer_gates_table(self):
        policy = json.loads((_REPO_ROOT / "skills/software-project-governance/core/"
                             "dispatch-policy.json").read_text(encoding="utf-8"))
        review = policy["workorder_types"]["review"]
        self.assertEqual(review["roles"], [])
        self.assertTrue(review["requires_gate"])
        self.assertEqual(review["signer_table"],
                         "core/loop-engineering-registry.json#reviewer_gates")
        # Policy carries only fields the machine reads; snapshot budget lives
        # in checks/snapshot_domain.py and registration fields are the
        # dispatch_check registration output (documented in M7.6c/TOOLS-063).
        self.assertNotIn("session_snapshot", policy)
        self.assertNotIn("registration_fields", policy)


class CliTests(unittest.TestCase):
    def _run(self, *args):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.run(
            [sys.executable, str(CLI), "dispatch", "check", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=120, check=False)

    def test_cli_ok_json_exit_zero(self):
        result = self._run("--workorder-type", "review", "--role",
                           "requirement-reviewer", "--gate", "G2")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "dispatch-check/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["warnings"], [])

    def test_cli_review_without_gate_warns_and_exits_zero(self):
        result = self._run("--workorder-type", "review", "--role",
                           "release-reviewer")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["gate_check"], "not_requested")
        self.assertEqual(payload["warnings"][0]["kind"], "review_without_gate")
        self.assertEqual(payload["warnings"][0]["message"],
                         "review work order without --gate: gate-role mapping not verified")

    def test_cli_misdispatch_exit_2_and_text(self):
        result = self._run("--workorder-type", "review", "--role",
                           "design-reviewer", "--gate", "G2", "--format", "text")
        self.assertEqual(result.returncode, 2)
        self.assertIn("rejected", result.stdout)
        self.assertIn("requirement-reviewer", result.stdout)

    def test_cli_bare_dispatch_requires_action(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        result = subprocess.run(
            [sys.executable, str(CLI), "dispatch"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=120, check=False)
        self.assertNotEqual(result.returncode, 0)


class Python39Tests(unittest.TestCase):
    def test_module_and_tests_are_python39_parseable(self):
        for name in ("dispatch_check.py",):
            source = (_INFRA_DIR / name).read_text(encoding="utf-8")
            tree = ast.parse(source, feature_version=(3, 9))
            self.assertIn("from __future__ import annotations", source)
            imported = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    imported.add((node.module or "").split(".")[0])
            self.assertTrue(imported <= {"__future__", "argparse", "json",
                                         "sys", "pathlib"}, imported)
        source = (_HERE / "test_dispatch_check.py").read_text(encoding="utf-8")
        ast.parse(source, feature_version=(3, 9))
        tree = ast.parse(source, feature_version=(3, 9))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "zip"):
                self.assertFalse(any(k.arg == "strict" for k in node.keywords))
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write_text"):
                self.assertFalse(any(k.arg == "newline" for k in node.keywords))


if __name__ == "__main__":
    unittest.main()
