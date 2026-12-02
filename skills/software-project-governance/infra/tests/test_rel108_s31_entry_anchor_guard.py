"""S31 protects the rendered navigation entry independently of projection drift."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from repository_projection import INJECTION_CONTRACT_ANCHORS, check_injection_contract
from sync_entry_projection import (
    CANONICAL_SOURCE,
    apply_entry_projection,
    build_sync_report,
    load_canonical_templates,
)


NAVIGATION = "下一步导航"


class RenderedEntryAnchorGuardTests(unittest.TestCase):
    def new_package(self):
        directory = tempfile.TemporaryDirectory(prefix="s31-rendered-entry-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for relative in {*INJECTION_CONTRACT_ANCHORS, CANONICAL_SOURCE.as_posix()}:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / relative, target)
        return root

    def render_workspace(self, root, *, profile="standard", primary="CLAUDE.md"):
        for name in ("CLAUDE.md", "AGENTS.md"):
            (root / name).write_text("# Local entry\n", encoding="utf-8")
        apply_entry_projection(root, profile=profile, primary=primary)
        sync = build_sync_report(root, profile=profile, primary=primary)
        self.assertTrue(sync["pass"], sync["issues"])
        self.assertEqual({entry["file"]: entry["kind"] for entry in sync["entries"]},
                         {primary: "full", sync["secondary"]: "thin"})
        return sync

    def remove_from_template(self, root, profile):
        path = root / CANONICAL_SOURCE
        raw = path.read_text(encoding="utf-8")
        content = load_canonical_templates(root)[profile]
        self.assertIn(NAVIGATION, content)
        self.assertEqual(raw.count(content), 1)
        # Preserve the keyword in the source file, but outside the rendered profile.
        path.write_text(raw.replace(content, content.replace(NAVIGATION, "后续安排"))
                        + f"\n模板外示例（不会注入）：{NAVIGATION}\n", encoding="utf-8")

    def test_synced_entries_can_still_fail_the_rendered_contract(self):
        for template, missing in (("lightweight", {"lightweight"}),
                                  ("standard", {"standard", "strict"}),
                                  ("secondary-thin", {"secondary-thin"})):
            with self.subTest(template=template):
                root = self.new_package()
                self.remove_from_template(root, template)
                self.render_workspace(root, profile=template if template != "secondary-thin" else "standard")
                checked = check_injection_contract(root)
                reports = [item for item in checked["issues"] if NAVIGATION in item]
                self.assertEqual(len(reports), len(missing), checked)
                self.assertEqual(checked["entry_regeneration_hints"], [])
                for name in missing:
                    self.assertTrue(any(f"[{name}]" in issue and CANONICAL_SOURCE.as_posix() in issue
                                        for issue in reports), reports)

    def test_both_real_platform_roles_and_packaged_sources_pass(self):
        root = self.new_package()
        # The global registry checks the package even with no generated entry files.
        bare = check_injection_contract(root)
        self.assertEqual(bare["issues"], [])
        fleet = bare["rendered_entry_staged"]["ADR-021-B1a"]
        self.assertEqual({profile for profile, active in fleet.items() if active},
                         {"lightweight", "standard", "strict"})
        self.assertIn("secondary-thin", fleet)
        self.assertNotIn("AGENTS.md", INJECTION_CONTRACT_ANCHORS)
        self.assertNotIn("CLAUDE.md", INJECTION_CONTRACT_ANCHORS)
        for profile, primary in (("lightweight", "CLAUDE.md"), ("standard", "AGENTS.md"), ("strict", "CLAUDE.md")):
            with self.subTest(profile=profile, primary=primary):
                sync = self.render_workspace(root, profile=profile, primary=primary)
                other = sync["secondary"]
                self.assertIn(f"{primary}", (root / other).read_text(encoding="utf-8"))
                view = check_injection_contract(root)
                self.assertEqual(view["issues"], [])
                self.assertEqual(view["entry_regeneration_hints"], [])
                self.assertEqual(view["staged"], bare["staged"])

    def test_generated_drift_keeps_existing_sync_owner_and_provides_remedy(self):
        root = self.new_package()
        self.render_workspace(root)
        thin = root / "AGENTS.md"
        text = thin.read_text(encoding="utf-8")
        thin.write_text(text.replace(NAVIGATION, "后续安排")
                        + f"\n## 手工段\n\n仅提到{NAVIGATION}\n", encoding="utf-8")
        before = thin.read_bytes()
        self.assertTrue(any("bootstrap drift" in issue and "AGENTS.md" in issue
                            for issue in build_sync_report(root)["issues"]))
        report = check_injection_contract(root)
        self.assertEqual(report["issues"], [])
        hint, = report["entry_regeneration_hints"]
        self.assertIn("AGENTS.md", hint)
        self.assertIn(NAVIGATION, hint)
        self.assertIn("sync_entry_projection.py", hint)
        self.assertIn("--profile", hint)
        self.assertIn("--primary", hint)
        self.assertIn("--write", hint)
        self.assertEqual(thin.read_bytes(), before)
        apply_entry_projection(root)
        self.assertTrue(build_sync_report(root)["pass"])
        self.assertEqual(check_injection_contract(root)["entry_regeneration_hints"], [])

    def test_full_entry_drift_with_all_profiles_healthy_gets_a_regeneration_hint(self):
        for profile, primary in (("lightweight", "CLAUDE.md"),
                                 ("standard", "AGENTS.md"), ("strict", "CLAUDE.md")):
            with self.subTest(profile=profile, primary=primary):
                root = self.new_package()
                self.render_workspace(root, profile=profile, primary=primary)
                entry = root / primary
                original = entry.read_text(encoding="utf-8")
                entry.write_text(original.replace(NAVIGATION, "后续安排"), encoding="utf-8")
                before = entry.read_bytes()
                sync = build_sync_report(root, profile=profile, primary=primary)
                self.assertFalse(sync["pass"])
                result = check_injection_contract(root)
                self.assertEqual(result["issues"], [])
                hint, = result["entry_regeneration_hints"]
                self.assertIn(primary, hint)
                self.assertIn(NAVIGATION, hint)
                self.assertIn("--profile", hint)
                self.assertIn("--primary", hint)
                self.assertEqual(entry.read_bytes(), before)
                apply_entry_projection(root, profile=profile, primary=primary)
                self.assertTrue(build_sync_report(root, profile=profile, primary=primary)["pass"])
                self.assertEqual(check_injection_contract(root)["entry_regeneration_hints"], [])

    def test_full_entry_with_ambiguous_anchor_expectation_defers_to_profile_sync(self):
        root = self.new_package()
        self.remove_from_template(root, "lightweight")
        self.render_workspace(root, profile="strict")
        entry = root / "CLAUDE.md"
        entry.write_text(entry.read_text(encoding="utf-8").replace(NAVIGATION, "后续安排"),
                         encoding="utf-8")
        before = entry.read_bytes()
        report = check_injection_contract(root)
        self.assertTrue(any("[lightweight]" in finding for finding in report["issues"]))
        self.assertEqual(report["entry_regeneration_hints"], [])
        self.assertFalse(build_sync_report(root, profile="strict")["pass"])
        self.assertEqual(entry.read_bytes(), before)

    def test_malformed_template_is_reported_and_existing_anchor_still_fails(self):
        root = self.new_package()
        (root / CANONICAL_SOURCE).write_text(f"# Broken source\n\n{NAVIGATION}\n", encoding="utf-8")
        dsh = root / "adapters/dsh/AGENTS.md.template"
        dsh.write_text(dsh.read_text(encoding="utf-8").replace("关键行为契约", "旧约定"), encoding="utf-8")
        issues = check_injection_contract(root)["issues"]
        self.assertTrue(any(CANONICAL_SOURCE.as_posix() in item and "template" in item for item in issues), issues)
        self.assertTrue(any("adapters/dsh/AGENTS.md.template" in item and "关键行为契约" in item
                            for item in issues), issues)
