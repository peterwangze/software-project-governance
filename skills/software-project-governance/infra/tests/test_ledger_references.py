"""Local Markdown fragments in the Check 12 file graph, and the reference
grammar / resolver that FEAT-152 / D6 lifted to module level so the
scenario-card generator rebases a verbatim slice with exactly the resolver the
cross-reference check judges by."""
from pathlib import Path
import sys
import tempfile
import unittest

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))
import ledger_references as lr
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


class SharedGrammarTests(unittest.TestCase):
    """The contract both callers (the check and the card generator) rely on:
    positions address the ORIGINAL line, code-block stepping follows the
    checker's skip rules, and the resolver's namespaces resolve as documented."""

    def test_positions_address_the_original_line(self):
        line = '- 见 `core/lifecycle.md` 与 [生命周期](../core/lifecycle.md#m4) 及 docs/x.md，另见 `a/b.py`。'
        refs = lr.extract_line_references(line)
        self.assertEqual([(r["kind"], line[r["start"]:r["end"]]) for r in refs],
                         [("backticked", "core/lifecycle.md"), ("backticked", "a/b.py"),
                          ("link", "../core/lifecycle.md#m4"), ("bare", "docs/x.md")])
        link = next(r for r in refs if r["kind"] == "link")
        self.assertEqual((link["target"], link["href"]), ("../core/lifecycle.md", "../core/lifecycle.md#m4"))

    def test_inline_code_is_stripped_for_links_and_bare_paths_only(self):
        refs = lr.extract_line_references("`[not a link](x/y.md)` [real](x/z.md) `q/r.md`")
        # x/y.md sits inside inline code and is not itself a backticked path; a
        # link href without a fragment is also seen by the bare-path pattern (pre-existing).
        self.assertEqual({(r["kind"], r["target"]) for r in refs},
                         {("backticked", "q/r.md"), ("link", "x/z.md"), ("bare", "x/z.md")})

    def test_external_and_anchor_only_links_are_not_references(self):
        refs = lr.extract_line_references("[a](https://x/y.md) [b](#sec) [c](mailto:a@b.md) [d](commands/governance.md)")
        self.assertEqual({r["target"] for r in refs}, {"commands/governance.md"})
        self.assertIn("link", {r["kind"] for r in refs})

    def test_strip_inline_code_keeps_a_position_map(self):
        original = "ab `cd` ef"
        stripped, index_map = lr.strip_inline_code(original)
        self.assertEqual(stripped, "ab  ef")
        self.assertEqual(len(index_map), len(stripped) + 1)
        self.assertEqual("".join(original[index_map[k]] for k in range(len(stripped))), stripped)
        self.assertEqual(index_map[-1], len(original))

    def test_code_block_stepping(self):
        state, seen = False, []
        for line in ["prose", "```md", "[in](a/b.md)", "```", "    [ind](c/d.md)", "\t[x](e/f.md)", "after"]:
            skip, state = lr.step_code_state(line, state)
            seen.append(skip)
        # one boolean toggled by either fence marker, exactly as the check always did
        self.assertEqual(seen, [False, True, True, True, True, True, False])
        self.assertFalse(state)

    def test_three_resolver_namespaces(self):
        root = INFRA.parents[2]  # any absolute root; resolution is lexical
        bp = "skills/software-project-governance/references/behavior-protocol.md"
        card = "skills/software-project-governance/core/cards/m7-4.md"
        lifecycle = (root / "skills/software-project-governance/core/lifecycle.md").resolve()
        self.assertEqual(lr.normalize_ref_target(" ./a/b.md "), "a/b.md")
        self.assertEqual(lr.normalize_ref_target("python x/y.py"), "x/y.py")
        # root-relative regardless of the carrying file — .governance/ included, so a ledger path
        # is location-independent AND runtime-generated (never judged, never rebased)
        self.assertEqual(lr.resolve_ref(root, bp, "commands/governance.md"), (root / "commands/governance.md").resolve())
        self.assertEqual(lr.resolve_ref(root, card, ".governance/plan-tracker.md"),
                         (root / ".governance/plan-tracker.md").resolve())
        self.assertEqual(lr.resolve_ref(root, card, "core/lifecycle.md"), lifecycle)   # skill-root-relative
        self.assertEqual(lr.resolve_ref(root, bp, "../core/lifecycle.md"), lifecycle)   # source-relative
        self.assertEqual(lr.resolve_ref(root, card, "../core/lifecycle.md"),
                         (root / "skills/software-project-governance/core/core/lifecycle.md").resolve())
        self.assertTrue(lr.is_runtime_generated_ref(".governance/plan-tracker.md"))
        self.assertTrue(lr.is_runtime_generated_ref("project/e2e-test-project/skills/x/SKILL.md"))
        self.assertFalse(lr.is_runtime_generated_ref("project/e2e-test-project/README.md"))

    def test_placeholders(self):
        for target in ("skill/a/b.md", "relative/x.md", "<id>/x.md", "a/{b}/x.md", "a/*/x.md"):
            self.assertTrue(lr.is_placeholder_ref(target), target)
        self.assertFalse(lr.is_placeholder_ref("core/x.md"))
