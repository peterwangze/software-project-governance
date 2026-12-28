"""The S33 navigation entry and mirror contracts use the real projection source."""

from pathlib import Path
import sys
import unittest


INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parents[2]
E2E = REPO / "project/e2e-test-project"
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from sync_entry_projection import (
    bootstrap_boundary_titles,
    bootstrap_section_span,
    build_sync_report,
    load_canonical_templates,
    render_thin_pointer,
)


class EntryNavigationTextTests(unittest.TestCase):
    def test_canonical_profiles_render_the_navigation_trigger(self):
        templates = load_canonical_templates(REPO)
        templates["secondary-thin"] = render_thin_pointer(templates["secondary-thin"], "CLAUDE.md")
        for profile in ("lightweight", "standard", "strict", "secondary-thin"):
            with self.subTest(profile=profile):
                text = templates[profile]
                self.assertIn("全部收尾或被阻断", text)
                self.assertIn("下一步导航", text)
                self.assertIn("M5.8", text)

    def test_generated_entries_keep_the_navigation_in_the_managed_section(self):
        templates = load_canonical_templates(REPO)
        headings = bootstrap_boundary_titles(*templates.values())
        for project in (REPO, E2E):
            report = build_sync_report(project, source_root=REPO)
            self.assertEqual(report["issues"], [])
            for entry in report["entries"]:
                if project == REPO and entry["file"] == "CLAUDE.md" and entry["state"] == "absent":
                    continue  # The repo's local Claude entry is ignored, including in clean CI checkouts.
                with self.subTest(project=project, entry=entry["file"]):
                    self.assertEqual(entry["state"], "present")
                    text = (project / entry["file"]).read_text(encoding="utf-8")
                    start, end = bootstrap_section_span(text, headings)
                    self.assertIn("下一步导航", text[start:end])

    def test_persona_and_dsh_preserve_their_distinct_navigation_roles(self):
        # FIX-708 R1 (design §2 items 36/37; DEC-639/P11): the rest-point
        # confirmation clause is replaced by "authorized work continues and
        # notifies; only new authorization asks". The old mode anchors are
        # updated instead of pinning the removed copy.
        persona = (REPO / "agent-presets/governance/persona.md.template").read_text(encoding="utf-8")
        for anchor in ("完成必推荐", "下一步导航", "task-priority-analysis", "三要素", "推荐卡",
                       "已授权直接继续并通知", "需要新授权才问"):
            self.assertIn(anchor, persona)
        dsh = (REPO / "adapters/dsh/AGENTS.md.template").read_text(encoding="utf-8")
        for anchor in ("关键行为契约", "下一步导航", "全部收尾或被阻断",
                       "已授权直接继续并通知", "需要新授权才问"):
            self.assertIn(anchor, dsh)

    def test_navigation_command_help_and_schema_are_mirrored(self):
        for path in ("commands/governance.md", "commands/governance-init.md", "commands/governance/snapshot-schema.md"):
            with self.subTest(path=path):
                content = (REPO / path).read_bytes()
                self.assertEqual(content, (E2E / path).read_bytes())
                self.assertIn("下一步导航", content.decode("utf-8"))
        router = (REPO / "commands/governance.md").read_text(encoding="utf-8")
        self.assertIn("`next-nav --record`", router)
        self.assertIn("下一步导航快照（手工）", router)
        schema = (REPO / "commands/governance/snapshot-schema.md").read_text(encoding="utf-8")
        self.assertIn("**推荐快照引用**", schema)
        self.assertIn("**导航快照引用**", schema)
