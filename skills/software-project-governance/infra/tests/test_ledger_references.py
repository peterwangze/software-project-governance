"""Local Markdown fragments in the Check 12 file graph."""
from pathlib import Path
import sys
import tempfile
import unittest

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))
from ledger_references import check_cross_references


class LocalLinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.validator = self.root / "validator.py"
        self.validator.write_text("", encoding="utf-8")
        (self.root / "commands").mkdir()

    def scan(self):
        return check_cross_references(product_root=self.root, validator_path=self.validator,
                                      quote_sync_issues=lambda: [], check_exploration_channels=lambda: {})

    def test_existing_files_and_missing_fragment_link_keep_the_correct_diagnostic(self):
        (self.root / "commands/guide.md").write_text("## Notes\n", encoding="utf-8")
        (self.root / "commands/index.md").write_text(
            "[first](./guide.md#notes)\n[second](./guide.md#notes/section.md)\n"
            "[missing](./gone.md#notes/section.md)\n"
            "[local](#notes/section.md) [remote](https://example.org/a#notes/section.md)\n",
            encoding="utf-8")
        self.assertEqual(self.scan()["dangling"], [
            {"source": "commands/index.md", "line": 3, "target": "./gone.md#notes/section.md"},
        ])

    def test_parallel_fragment_links_only_form_a_cycle_when_the_target_links_back(self):
        first = self.root / "commands/first.md"
        second = self.root / "commands/second.md"
        first.write_text("[one](second.md#one) [two](second.md#two)\n", encoding="utf-8")
        second.write_text("## One\n## Two\n", encoding="utf-8")
        self.assertEqual(self.scan()["cycles"], [])
        second.write_text("[return](first.md#start)\n", encoding="utf-8")
        result = self.scan()
        self.assertEqual(result["dangling"], [])
        self.assertEqual(len(result["cycles"]), 1)
        cycle = result["cycles"][0]
        self.assertEqual(cycle[0], cycle[-1])
        self.assertEqual(set(cycle), {"commands/first.md", "commands/second.md"})

    def test_literal_paths_plain_links_and_deprecation_keep_their_own_meanings(self):
        (self.root / "commands/has#v1.md").write_text("literal file\n", encoding="utf-8")
        self.validator.write_text('target = ROOT / "commands/has#v1.md"\n'
                                  'target = ROOT / "commands/absent#v1.md"\n', encoding="utf-8")
        deprecated = "skills/software-project-governance/skills/old.md"
        target = self.root / deprecated
        target.parent.mkdir(parents=True)
        target.write_text("## Old\n", encoding="utf-8")
        href = deprecated + "#old"
        (self.root / "commands/index.md").write_text(
            f"`commands/has#v1.md`\n[old]({href})\n[missing](plain.md)\ncommands/bare.md\n",
            encoding="utf-8")
        result = self.scan()
        self.assertCountEqual(result["dangling"], [
            {"source": "validator.py", "line": 2, "target": "commands/absent#v1.md"},
            {"source": "commands/index.md", "line": 3, "target": "plain.md"},
            {"source": "commands/index.md", "line": 4, "target": "commands/bare.md"},
        ])
        self.assertEqual(result["deprecated"], [
            {"source": "commands/index.md", "line": 2, "target": href,
             "deprecated_pattern": "skills/software-project-governance/skills/"},
        ])
