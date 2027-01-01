"""FEAT-152 / D6 — 常驻不可裁剪清单 K-1..K-6 (design §7.3).

Two assertion faces, as the design specifies:

* ``check-injection-budget`` gains the resident LOWER bound — every K item
  must be present on its declared resident surfaces; a miss is FAIL.
* ``check-injection-contract`` carries the K anchors (K-1..K-5 as keywords on
  the canonical sources) and K-6 as the frozen pre-D6 anchor registry floor.

Plus the card budget face of the same report (cards ≤ 2,000 tok, lookup return
≤ 4,096 B) and the K-5 projection that closed the real gap (non-DSH hosts had
no resident real-environment boundary).
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parents[2]
sys.path.insert(0, str(INFRA))

import repository_projection as rp  # noqa: E402
from checks import card_budget  # noqa: E402
from checks import injection_budget as ib  # noqa: E402
from sync_entry_projection import load_canonical_templates, render_thin_pointer, PRIMARY_DEFAULT  # noqa: E402

SURFACE_FILES = (
    "agent-presets/governance/persona.md.template",
    "commands/governance-init.md",
    "adapters/dsh/AGENTS.md.template",
    "skills/software-project-governance/SKILL.md",
    "skills/software-project-governance/references/behavior-protocol.md",
)


def _all_present():
    return {
        "persona": "需要新授权才问；真实环境必防护 三选一 逐条上报；关键行为契约",
        "entry-template": "项目质量原则 resolved_root_ok 新授权 发布须有用户授权 真实环境 逐条上报 关键行为契约",
        "secondary-entry-template": "项目质量原则 resolved_root_ok 新授权 发布须有用户授权 真实环境 逐条上报",
        "agent-instructions": "resolved_root_ok 新授权 关键行为契约",
    }


class ResidentChecklistUnitTests(unittest.TestCase):
    def test_table_is_k1_to_k6_with_anchors_and_surfaces(self):
        self.assertEqual([item["id"] for item in ib.RESIDENT_CHECKLIST],
                         ["K-1", "K-2", "K-3", "K-4", "K-5", "K-6"])
        for item in ib.RESIDENT_CHECKLIST:
            self.assertTrue(item["anchors"], item["id"])
            self.assertTrue(item["surfaces"], item["id"])
            self.assertTrue(item["why"], item["id"])
            for surface in item["surfaces"]:
                self.assertIn(surface, ("persona", "entry-template", "secondary-entry-template",
                                        "agent-instructions"), item["id"])

    def test_all_present_reports_six_of_six_and_no_issue(self):
        result = ib.check_resident_checklist(_all_present())
        self.assertEqual(result["present"], 6)
        self.assertEqual(result["required"], 6)
        self.assertEqual(result["issues"], [])

    def test_one_missing_anchor_fails_closed_and_names_the_surface(self):
        texts = _all_present()
        texts["entry-template"] = texts["entry-template"].replace("逐条上报", "")
        result = ib.check_resident_checklist(texts)
        self.assertEqual(result["present"], 5)
        k5 = next(item for item in result["items"] if item["id"] == "K-5")
        self.assertEqual(k5["missing"], ["entry-template:逐条上报"])
        self.assertEqual(len(result["issues"]), 1)
        self.assertIn("K-5", result["issues"][0])
        self.assertIn("entry-template:逐条上报", result["issues"][0])

    def test_unresolved_surface_fails_every_item_declared_on_it(self):
        texts = _all_present()
        texts["entry-template"] = ""
        result = ib.check_resident_checklist(texts)
        missing_ids = {item["id"] for item in result["items"] if not item["present"]}
        self.assertEqual(missing_ids, {"K-1", "K-2", "K-3", "K-4", "K-5", "K-6"})
        self.assertEqual(len(result["issues"]), 6)


class ResidentChecklistRealTreeTests(unittest.TestCase):
    def test_every_profile_passes_with_six_of_six(self):
        for profile in ib.INJECTION_BUDGET_PROFILES:
            with self.subTest(profile=profile):
                report = ib.check_injection_budget(REPO, profile=profile)
                self.assertEqual(report["verdict"], "PASS", report["issues"])
                self.assertEqual(report["resident_checklist"]["present"], 6)
                self.assertEqual(report["resident_checklist"]["issues"], [])
                self.assertLessEqual(report["tokens"], ib.INJECTION_BUDGET_TOKENS)

    def test_k5_gap_fails_the_budget_when_the_entry_template_loses_it(self):
        """Strip the K-5 line from a copy of the canonical source -> FAIL on K-5."""
        root = Path(tempfile.mkdtemp(prefix="spg-k5-"))
        for rel in SURFACE_FILES:
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, target)
        init = root / "commands/governance-init.md"
        text = init.read_text(encoding="utf-8")
        self.assertIn("逐条上报", text)
        init.write_text(text.replace("安全边界：真实环境操作前三选一", "安全边界（已削弱）：操作前三选一")
                        .replace("并逐条上报", ""), encoding="utf-8")
        report = ib.check_injection_budget(root, profile="lightweight")
        k5 = next(item for item in report["resident_checklist"]["items"] if item["id"] == "K-5")
        self.assertFalse(k5["present"])
        self.assertIn("entry-template:真实环境", k5["missing"])
        self.assertIn("entry-template:逐条上报", k5["missing"])
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(any("resident checklist K-5" in issue for issue in report["issues"]))

    def test_rendered_report_names_each_k_item(self):
        import contextlib
        import io
        report = ib.check_injection_budget(REPO, profile="standard")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ib.format_budget_report(report)
        text = out.getvalue()
        self.assertIn("Resident checklist (FEAT-152 / D6 lower bound, design §7.3 K-1..K-6): 6/6 present", text)
        for n in range(1, 7):
            self.assertIn(f"K-{n}: present", text)
        self.assertIn("Scenario cards (FEAT-152 / D6, design §7.3):", text)


class K5ProjectionTests(unittest.TestCase):
    def test_k5_card_is_projected_into_every_entry_template(self):
        rendered = load_canonical_templates(REPO)
        rendered["secondary-thin"] = render_thin_pointer(rendered["secondary-thin"], PRIMARY_DEFAULT)
        for profile in ("lightweight", "standard", "strict", "secondary-thin"):
            with self.subTest(profile=profile):
                self.assertIn("真实环境", rendered[profile])
                self.assertIn("逐条上报", rendered[profile])
        self.assertIn("resident-safety-boundary", (REPO / "skills/software-project-governance/core/rules/projections.json").read_text(encoding="utf-8"))
        self.assertTrue((REPO / "skills/software-project-governance/core/rules/resident-safety-boundary.md").is_file())


class ContractAnchorTests(unittest.TestCase):
    def test_live_registry_carries_the_k_anchors(self):
        live = rp.INJECTION_CONTRACT_ANCHORS
        self.assertIn("新授权", live["agent-presets/governance/persona.md.template"])      # K-3
        self.assertIn("新授权", live["adapters/dsh/AGENTS.md.template"])                   # K-3
        self.assertIn("resolved_root_ok", live["adapters/dsh/AGENTS.md.template"])         # K-2
        for anchor in ("项目质量原则", "resolved_root_ok", "新授权", "发布须有用户授权", "真实环境", "逐条上报"):
            self.assertIn(anchor, live["commands/governance-init.md"])                      # K-1..K-5

    def test_real_tree_contract_asserts_k1_to_k6(self):
        result = rp.check_injection_contract(REPO)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["k6_baseline_weakened"], [])
        for n in range(1, 7):
            self.assertTrue(result["k_anchors"].get(f"K-{n}"), f"K-{n}")

    def test_k6_floor_fails_closed_when_a_baseline_anchor_is_dropped(self):
        import copy
        weakened = copy.deepcopy(rp.INJECTION_CONTRACT_ANCHORS)
        weakened["agent-presets/governance/persona.md.template"].remove("逐条上报")
        weakened["commands/governance-init.md"].remove("下一步导航")
        result = rp.check_injection_contract(REPO, injection_contract_anchors=weakened)
        self.assertTrue(any("K-6" in issue and "persona.md.template: K-6 baseline anchor dropped: 逐条上报" in issue
                            for issue in result["issues"]))
        self.assertTrue(any("下一步导航" in issue for issue in result["k6_baseline_weakened"]))
        self.assertEqual(result["k_anchors"]["K-6"], [])

    def test_k6_floor_allows_additions_and_is_the_pre_d6_registry(self):
        self.assertEqual(rp.INJECTION_CONTRACT_BASELINE_ANCHORS["adapters/dsh/AGENTS.md.template"],
                         ["关键行为契约"])
        self.assertEqual(rp.INJECTION_CONTRACT_BASELINE_ANCHORS["commands/governance-init.md"],
                         ["下一步导航", "resolved_root_ok", "项目质量原则", "发布须有用户授权"])
        for relative, anchors in rp.INJECTION_CONTRACT_BASELINE_ANCHORS.items():
            for anchor in anchors:
                self.assertIn(anchor, rp.INJECTION_CONTRACT_ANCHORS[relative])


class CardBudgetFaceTests(unittest.TestCase):
    def test_real_tree_card_budget_is_clean_and_bounded(self):
        result = card_budget.check_card_budget(REPO)
        self.assertEqual(result["issues"], [])
        # P11 (FEAT-153 / D7): the D7 protocol section m7-6c and two new tool
        # entries (TOOL-062 context-burden, TOOL-063 dispatch check) add 3
        # cards; the D6 pin 127 is adjusted to 130 (all cards <= 2,000 tok).
        # P11 (FEAT-155 / D13): the new tool entry TOOL-064 (handoff-export)
        # adds 1 card; the pin is adjusted 130 -> 131 (all cards <= 2,000 tok).
        # P11 (FEAT-154 / D8): the new tool entry TOOL-065 (closeout-cleanup /
        # Check 46) adds 1 card; the pin is adjusted 131 -> 132 (all cards
        # <= 2,000 tok).
        self.assertEqual(result["cards"], 132)
        self.assertLessEqual(result["max_card_tokens"], card_budget.CARD_BUDGET_TOKENS)
        self.assertLessEqual(result["worst_return_bytes"], card_budget.CARD_RETURN_BYTES)
        self.assertLessEqual(result["worst_text_bytes"], card_budget.CARD_RETURN_BYTES)
        self.assertGreater(result["probes"], result["cards"])
        # the same face rides the injection budget report and the verdict
        report = ib.check_injection_budget(REPO)
        self.assertEqual(report["card_budget"]["issues"], [])
        self.assertEqual(report["verdict"], "PASS")

    def test_root_without_cards_is_an_explicit_skip(self):
        root = Path(tempfile.mkdtemp(prefix="spg-nocards-"))
        result = card_budget.check_card_budget(root)
        self.assertTrue(result["skipped"])
        self.assertEqual(result["issues"], [])

    def test_root_with_manifest_but_no_index_fails_closed(self):
        root = Path(tempfile.mkdtemp(prefix="spg-broken-"))
        (root / card_budget._CARDS_DIR).mkdir(parents=True)
        (root / card_budget._CARDS_DIR / "manifest.json").write_text("{}", encoding="utf-8")
        result = card_budget.check_card_budget(root)
        self.assertTrue(result["issues"])
        self.assertTrue(any("card projection:" in issue for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
