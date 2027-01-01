"""FEAT-152 / D6 — scenario cards: generated verbatim projections of the rule
authorities (design §7.3 "卡片化与预算").

Covers the generator ``infra/sync_scenario_cards.py``: the partition tiles the
authorities, every card is within the 2,000-token budget, cards are verbatim
slices, cuts / id overrides fail closed, drift / surplus / missing are reported,
``--write`` restores and is idempotent, and the CLI exit contract holds.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parents[2]
sys.path.insert(0, str(INFRA))

import sync_scenario_cards as ssc  # noqa: E402
from ledger_references import (  # noqa: E402
    extract_line_references,
    is_placeholder_ref,
    is_runtime_generated_ref,
    normalize_ref_target,
    resolve_ref,
    step_code_state,
)

CARDS = REPO / ssc.CARDS_DIR
BP = "skills/software-project-governance/references/behavior-protocol.md"
TOOLS = "skills/software-project-governance/infra/TOOLS.md"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _tree(text_bp: str, text_tools: str, *, budget=2000, cuts=(), ids=()):
    """A minimal synthetic tree carrying the real manifest shape."""
    root = Path(tempfile.mkdtemp(prefix="spg-cards-"))
    _write(root / BP, text_bp)
    _write(root / TOOLS, text_tools)
    manifest = {
        "schema_version": 1,
        "budget_tokens": budget,
        "authorities": [
            {"path": BP, "root_id": "bp", "min_level": 2, "max_level": 4,
             "cuts": list(cuts), "ids": list(ids)},
            {"path": TOOLS, "root_id": "tools", "min_level": 3, "max_level": 4, "cuts": [], "ids": []},
        ],
    }
    _write(root / ssc.MANIFEST_PATH, json.dumps(manifest, ensure_ascii=False))
    return root


def _big(prefix: str, lines: int = 60) -> str:
    # ~30 CJK tokens per line → 60 lines ≈ 1,800 tok; 80 lines ≈ 2,400 tok.
    return "\n".join(f"{prefix} 第{i}行：这是一段用于撑大卡片体积的中文说明文字，用来测试预算。" for i in range(lines))


class PartitionTests(unittest.TestCase):
    def test_partition_tiles_each_real_authority(self):
        manifest = ssc.load_manifest(REPO)
        for authority in manifest["authorities"]:
            text = (REPO / authority["path"]).read_text(encoding="utf-8")
            partition = ssc.partition_authority(text, authority)
            covered = sorted(
                [(r["start"], r["end"]) for r in partition["cards"] + partition["non_carded"]])
            cursor = 1
            for start, end in covered:
                self.assertEqual(start, cursor, f"{authority['path']}: gap before L{start}")
                self.assertLessEqual(start, end)
                cursor = end + 1
            self.assertEqual(cursor, partition["line_count"] + 1,
                             f"{authority['path']}: regions do not reach end of file")
            ids = [r["id"] for r in partition["cards"]]
            self.assertEqual(len(ids), len(set(ids)), "card ids must be unique")

    def test_headings_inside_code_fences_are_not_boundaries(self):
        text = "# T\n\n## A. one\n\n```md\n# not a heading\n## nor this\n```\n\n## B. two\n"
        authority = {"path": "x.md", "root_id": "x", "min_level": 2, "max_level": 4, "cuts": [], "pins": [], "ids": []}
        partition = ssc.partition_authority(text, authority)
        self.assertEqual([r["id"] for r in partition["cards"]], ["a", "b"])
        self.assertIn("# not a heading", text.split("\n")[partition["cards"][0]["start"] - 1:
                                                            partition["cards"][0]["end"]])

    def test_parent_with_children_contributes_only_its_preamble(self):
        text = "## M1. top\n\npreamble line\n\n### M1.1 child\n\nbody\n\n### M1.2 child\n\nbody2\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "cuts": [], "pins": [], "ids": []}
        partition = ssc.partition_authority(text, authority)
        by_id = {r["id"]: r for r in partition["cards"]}
        self.assertEqual(set(by_id), {"m1", "m1-1", "m1-2"})
        self.assertEqual(by_id["m1"]["parent"], None)
        self.assertEqual(by_id["m1-1"]["parent"], "m1")
        self.assertEqual(by_id["m1-2"]["parent"], "m1")
        self.assertLess(by_id["m1"]["end"], by_id["m1-1"]["start"])

    def test_tokenless_heading_under_a_card_takes_parent_x_ordinal(self):
        text = "## M3. 输出\n\n### 模板字段定义\n\nx\n\n### M3.1 DRI\n\ny\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "cuts": [], "pins": [], "ids": []}
        partition = ssc.partition_authority(text, authority)
        by_id = {r["id"]: r for r in partition["cards"]}
        # The real ``M3.1`` keeps ``m3-1``; the token-less sibling never collides with it.
        self.assertEqual(by_id["m3-1"]["title"], "M3.1 DRI")
        self.assertEqual(by_id["m3-x1"]["title"], "模板字段定义")

    def test_cut_splits_the_hosting_region_and_hangs_off_the_heading_card(self):
        text = "## M7.4. big\n\nintro\n\nSTEP MARK\n\nrest\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "pins": [], "ids": [],
                     "cuts": [{"before": "STEP MARK", "id": "m7-4-1", "title": "rest part"}]}
        partition = ssc.partition_authority(text, authority)
        by_id = {r["id"]: r for r in partition["cards"]}
        self.assertEqual(by_id["m7-4-1"]["parent"], "m7-4")
        self.assertEqual(by_id["m7-4-1"]["heading_id"], "m7-4")
        self.assertEqual(by_id["m7-4"]["end"] + 1, by_id["m7-4-1"]["start"])
        self.assertEqual(by_id["m7-4-1"]["title"], "rest part")

    def test_cut_inside_a_pinned_range_is_refused(self):
        # P3-2 (FEAT-152 R0): pins claim an atomic range; a cut inside it must
        # fail closed instead of silently splitting the pinned card.
        text = """## M4. top

### M4.1 会话快照模板

第一行

CUT HERE

最后一行

## M5. next

body
"""
        authority = {
            "path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4,
            "pins": [{"heading_prefix": "### M4.1", "until_prefix": "最后一行",
                      "id": "snapshot", "title": "snapshot"}],
            "ids": [],
            "cuts": [{"before": "CUT HERE", "id": "cut-1", "title": "inside pin"}],
        }
        with self.assertRaisesRegex(ssc.ScenarioCardError, "falls inside pinned range"):
            ssc.partition_authority(text, authority)

    def test_cut_prefix_must_match_exactly_one_line(self):
        for marker in ("NOPE", "dup"):
            text = "## A. x\n\ndup\ndup\n" if marker == "dup" else "## A. x\n\nbody\n"
            authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "pins": [], "ids": [],
                         "cuts": [{"before": marker, "id": "c1", "title": "t"}]}
            with self.subTest(marker=marker), self.assertRaises(ssc.ScenarioCardError):
                ssc.partition_authority(text, authority)

    def test_cut_in_non_carded_material_is_refused(self):
        # Level-1 title is never a boundary at min_level 2 → non-carded.
        text = "# Title\n\noverview row\n\n## A. x\n\nbody\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "pins": [], "ids": [],
                     "cuts": [{"before": "overview row", "id": "c1", "title": "t"}]}
        with self.assertRaisesRegex(ssc.ScenarioCardError, "outside every card region"):
            ssc.partition_authority(text, authority)

    def test_cut_on_a_region_first_line_is_refused(self):
        text = "## A. x\n\nbody\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "pins": [], "ids": [],
                     "cuts": [{"before": "## A. x", "id": "c1", "title": "t"}]}
        with self.assertRaisesRegex(ssc.ScenarioCardError, "already the first line"):
            ssc.partition_authority(text, authority)

    def test_id_override_must_name_exactly_one_boundary(self):
        for prefix in ("### nope", "### dup"):
            text = "## A. x\n\n### dup\n\n### dup\n" if prefix == "### dup" else "## A. x\n\nbody\n"
            authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "cuts": [], "pins": [],
                         "ids": [{"heading_prefix": prefix, "id": "named"}]}
            with self.subTest(prefix=prefix), self.assertRaises(ssc.ScenarioCardError):
                ssc.partition_authority(text, authority)

    def test_id_override_names_a_tokenless_heading(self):
        text = "## M3. 输出\n\n### 模板字段定义\n\nx\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "cuts": [], "pins": [],
                     "ids": [{"heading_prefix": "### 模板字段定义", "id": "m3-output-fields"}]}
        partition = ssc.partition_authority(text, authority)
        self.assertEqual([r["id"] for r in partition["cards"]], ["m3", "m3-output-fields"])

    def test_pin_makes_a_nested_range_atomic(self):
        text = "## M4. a\n\n### M4.1 b\n\nx\n\n# Tpl\n\n## inner\n\n## inner2\n\n## M5. c\n\ny\n"
        authority = {"path": "x.md", "root_id": "bp", "min_level": 2, "max_level": 4, "cuts": [], "ids": [],
                     "pins": [{"heading_prefix": "# Tpl", "until_prefix": "## M5. c",
                               "id": "tpl", "title": "template"}]}
        partition = ssc.partition_authority(text, authority)
        ids = [r["id"] for r in partition["cards"]]
        self.assertEqual(ids, ["m4", "m4-1", "tpl", "m5"])
        tpl = next(r for r in partition["cards"] if r["id"] == "tpl")
        body = text.split("\n")[tpl["start"] - 1:tpl["end"]]
        self.assertTrue(body[0].startswith("# Tpl"))
        self.assertTrue(any(line.startswith("## inner2") for line in body))
        self.assertFalse(any(line.startswith("## M5.") for line in body))


class RealTreeTests(unittest.TestCase):
    """The shipped manifest against the shipped authorities (cards generated)."""

    @classmethod
    def setUpClass(cls):
        if not (REPO / ssc.INDEX_PATH).is_file():
            raise unittest.SkipTest("cards not generated yet — run sync_scenario_cards.py --write")
        cls.index = json.loads((REPO / ssc.INDEX_PATH).read_text(encoding="utf-8"))
        cls.by_id = {entry["id"]: entry for entry in cls.index["cards"]}

    def test_every_card_is_within_budget(self):
        over = [e for e in self.index["cards"] if e["tokens"] > self.index["budget_tokens"]]
        self.assertEqual(over, [], [f"{e['id']}={e['tokens']}" for e in over])
        self.assertEqual(self.index["budget_tokens"], 2000)
        self.assertLessEqual(self.index["max_card_tokens"], 2000)

    def test_known_scenario_cards_exist(self):
        for card_id in ("m7-4", "m7-4-1", "m7-4-2", "m7-4-3", "m7-4-4", "m7-4-5", "m7-4-6",
                        "m7-4-7", "m7-4-8", "m5-6", "m5-6-1", "m5-8", "m5-8-1",
                        "tool-055", "tool-055-1", "tool-057", "tool-057-1", "tool-058", "tool-058-1",
                        "question-batch", "m4-2", "m10-3"):
            self.assertIn(card_id, self.by_id, card_id)
        # FEAT-152 / D6: m7-4-7-1 (step 6 nav) is a further cut of the M7.4
        # region; cut parts hang off the same heading card, so it joins the list.
        self.assertEqual(self.by_id["m7-4"]["children"],
                         ["m7-4-1", "m7-4-2", "m7-4-3", "m7-4-4", "m7-4-5", "m7-4-6",
                          "m7-4-7", "m7-4-7-1", "m7-4-8"])
        for card_id in self.by_id["m7-4"]["children"]:
            self.assertEqual(self.by_id[card_id]["parent"], "m7-4")

    def test_card_file_is_a_verbatim_slice_with_the_header(self):
        sources = {}
        for card_id in ("m7-4-6", "m5-3", "tool-061"):
            entry = self.by_id[card_id]
            if entry["source"] not in sources:
                sources[entry["source"]] = (REPO / entry["source"]).read_text(encoding="utf-8").split("\n")
            lines = sources[entry["source"]]
            text = (REPO / entry["path"]).read_text(encoding="utf-8")
            head, body = text.split("\n", 1)
            self.assertTrue(head.startswith(ssc.CARD_HEADER_PREFIX + card_id + " · "), card_id)
            expected = "\n".join(lines[entry["lines"][0] - 1:entry["lines"][1]]) + "\n"
            self.assertEqual(body, expected, card_id)

    def test_check_is_clean_and_write_is_idempotent(self):
        report = ssc.check_scenario_cards(REPO)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["cards"], self.index["card_count"])
        self.assertEqual(report["max_card_tokens"], self.index["max_card_tokens"])
        again = ssc.apply_scenario_cards(REPO)
        self.assertEqual(again["applied"], [])
        self.assertEqual(again["removed"], [])
        self.assertFalse(again["index_written"])
        self.assertEqual(again["issues"], [])

    def test_drift_surplus_and_missing_are_reported_and_write_restores(self):
        path = REPO / self.by_id["m5-3"]["path"]
        original = path.read_bytes()
        stray = CARDS / "zz-stray-card.md"
        gone = REPO / self.by_id["m6-verdict-scope"]["path"]
        gone_original = gone.read_bytes()
        try:
            path.write_text(path.read_text(encoding="utf-8") + "hand edit\n", encoding="utf-8")
            stray.write_text("<!-- spg-card zz · nowhere -->\n", encoding="utf-8")
            gone.unlink()
            report = ssc.check_scenario_cards(REPO)
            self.assertEqual(report["drifted"], ["m5-3"])
            self.assertEqual(report["surplus"], ["zz-stray-card"])
            self.assertEqual(report["missing"], ["m6-verdict-scope"])
            self.assertTrue(any("differs from its authority slice" in i for i in report["issues"]))
            self.assertTrue(any("surplus card file" in i for i in report["issues"]))
            self.assertTrue(any("card file missing" in i for i in report["issues"]))
            # dry-run changes nothing
            plan = ssc.apply_scenario_cards(REPO, dry_run=True)
            self.assertEqual(sorted(plan["applied"]), ["m5-3", "m6-verdict-scope"])
            self.assertEqual(plan["removed"], ["zz-stray-card"])
            self.assertTrue(stray.exists())
            self.assertEqual(ssc.check_scenario_cards(REPO)["drifted"], ["m5-3"])
            # write restores
            done = ssc.apply_scenario_cards(REPO)
            self.assertEqual(sorted(done["applied"]), ["m5-3", "m6-verdict-scope"])
            self.assertEqual(done["removed"], ["zz-stray-card"])
            self.assertFalse(stray.exists())
            self.assertEqual(ssc.check_scenario_cards(REPO)["issues"], [])
        finally:
            path.write_bytes(original)
            gone.write_bytes(gone_original)
            if stray.exists():
                stray.unlink()
        self.assertEqual(ssc.check_scenario_cards(REPO)["issues"], [])

    def test_stale_index_is_reported(self):
        index_path = REPO / ssc.INDEX_PATH
        original = index_path.read_bytes()
        try:
            payload = json.loads(original.decode("utf-8"))
            payload["cards"][0]["tokens"] += 1
            index_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            report = ssc.check_scenario_cards(REPO)
            self.assertTrue(any("index disagrees" in i for i in report["issues"]))
        finally:
            index_path.write_bytes(original)
        self.assertEqual(ssc.check_scenario_cards(REPO)["issues"], [])


class SyntheticTreeTests(unittest.TestCase):
    def test_oversized_leaf_without_a_cut_is_reported_and_write_refuses(self):
        root = _tree("## A. small\n\nok\n\n## B. big\n\n" + _big("B", 80) + "\n", "### TOOL-001: t\n\nx\n")
        report = ssc.check_scenario_cards(root)
        self.assertEqual([e["id"] for e in report["over_budget"]], ["b"])
        self.assertTrue(any("tok > budget" in i for i in report["issues"]))
        self.assertTrue(any("card file missing" in i for i in report["issues"]))
        refused = ssc.apply_scenario_cards(root)
        self.assertTrue(refused["refused"])
        self.assertEqual(refused["applied"], [])
        self.assertFalse((root / ssc.CARDS_DIR / "b.md").exists())

    def test_cut_brings_the_oversized_leaf_into_budget_and_write_lands(self):
        cuts = [{"before": "B 第40行", "id": "b-1", "title": "B second half"}]
        root = _tree("# Title\n\n## A. small\n\nok\n\n## B. big\n\n" + _big("B", 80) + "\n",
                     "### TOOL-001: t\n\nx\n", cuts=cuts)
        applied = ssc.apply_scenario_cards(root)
        self.assertFalse(applied["refused"])
        self.assertEqual(sorted(applied["applied"]), ["a", "b", "b-1", "tool-001"])
        self.assertTrue((root / ssc.INDEX_PATH).is_file())
        report = ssc.check_scenario_cards(root)
        self.assertEqual(report["issues"], [])
        self.assertLessEqual(report["max_card_tokens"], 2000)
        index = json.loads((root / ssc.INDEX_PATH).read_text(encoding="utf-8"))
        self.assertEqual(index["card_count"], 4)
        self.assertEqual([e["id"] for e in index["cards"] if e["parent"] == "b"], ["b-1"])
        # the non-carded title line of the BP-style authority is accounted
        self.assertTrue(any(meta["non_carded"] for meta in index["authorities"]))

    def test_authority_edit_drifts_the_card_until_regenerated(self):
        root = _tree("## A. one\n\nalpha\n", "### TOOL-001: t\n\nx\n")
        ssc.apply_scenario_cards(root)
        self.assertEqual(ssc.check_scenario_cards(root)["issues"], [])
        _write(root / BP, "## A. one\n\nalpha\n\nbeta\n")
        report = ssc.check_scenario_cards(root)
        self.assertEqual(report["drifted"], ["a"])
        ssc.apply_scenario_cards(root)
        self.assertEqual(ssc.check_scenario_cards(root)["issues"], [])

    def test_missing_manifest_or_authority_is_structural(self):
        root = _tree("## A. one\n\nalpha\n", "### TOOL-001: t\n\nx\n")
        (root / TOOLS).unlink()
        report = ssc.check_scenario_cards(root)
        self.assertTrue(any("authority missing" in i for i in report["structural_issues"]))
        self.assertTrue(report["issues"])
        (root / ssc.MANIFEST_PATH).unlink()
        with self.assertRaises(ssc.ScenarioCardError):
            ssc.load_manifest(root)


class LinkRebaseTests(unittest.TestCase):
    """A card is a verbatim slice living in another directory: a reference
    whose resolution depends on the carrying file is rewritten to designate
    the same file from the card (the cross-reference check's resolver, shared).
    """

    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((REPO / ssc.INDEX_PATH).read_text(encoding="utf-8"))
        cls.by_id = {entry["id"]: entry for entry in cls.index["cards"]}

    def _card_text(self, card_id):
        return (REPO / self.by_id[card_id]["path"]).read_text(encoding="utf-8")

    def test_real_location_dependent_links_are_rebased_and_counted(self):
        self.assertEqual(self.index["rebased_links"], 4)
        rebased = {entry["id"] for entry in self.index["cards"] if entry["rebased_links"]}
        self.assertEqual(rebased, {"m6-verdict-scope", "tool-016", "tool-048", "tool-054"})
        # behavior-protocol.md (references/) says ../core/lifecycle.md; infra/TOOLS.md says ../../../project/...
        self.assertIn("](core/lifecycle.md)", self._card_text("m6-verdict-scope"))
        self.assertNotIn("../core/lifecycle.md", self._card_text("m6-verdict-scope"))
        self.assertIn("](project/e2e-test-project/README.md#fixture-plugin-files)", self._card_text("tool-016"))
        for card_id in rebased:
            self.assertTrue((REPO / self.by_id[card_id]["path"]).is_file())

    def test_every_card_reference_designates_the_authority_target(self):
        """Corpus-wide target preservation: line by line, the references of a
        card resolve to exactly the files the authority's same line designates
        (or are the same placeholder / runtime ledger path), and code lines are
        byte-identical."""
        sources = {}

        def targets(source, line):
            found = set()
            for ref in extract_line_references(line):
                target = normalize_ref_target(ref["target"])
                if not target or is_placeholder_ref(target) or is_runtime_generated_ref(target):
                    found.add(("as-is", target))
                else:
                    found.add(resolve_ref(REPO, source, target))
            return found

        compared = 0
        for entry in self.index["cards"]:
            source = entry["source"]
            if source not in sources:
                sources[source] = (REPO / source).read_text(encoding="utf-8").split("\n")
            authority_lines = sources[source][entry["lines"][0] - 1:entry["lines"][1]]
            card_lines = self._card_text(entry["id"]).split("\n")[1:-1]  # header, trailing newline
            self.assertEqual(len(card_lines), len(authority_lines), entry["id"])
            in_code = [False, False]
            for lineno, (authority_line, card_line) in enumerate(zip(authority_lines, card_lines), 1):
                skip_authority, in_code[0] = step_code_state(authority_line, in_code[0])
                skip_card, in_code[1] = step_code_state(card_line, in_code[1])
                self.assertEqual(skip_authority, skip_card, (entry["id"], lineno))
                if skip_authority:
                    self.assertEqual(card_line, authority_line, (entry["id"], lineno))
                    continue
                expected = targets(source, authority_line)
                compared += len(expected)
                self.assertEqual(targets(entry["path"], card_line), expected, (entry["id"], lineno))
        self.assertGreater(compared, 100)

    def test_code_placeholders_ledger_paths_and_external_links_are_left_alone(self):
        bp = ("\n".join([
            "## M1. Links",
            "",
            "- relative: [lifecycle](../core/lifecycle.md)",
            "- root-relative already: [x](commands/governance.md)",
            "- fragment: [e2e](../../../project/e2e-test-project/README.md#fixture-plugin-files)",
            "- ledger: [plan](.governance/plan-tracker.md)",
            "- placeholder: [t](<id>/x.md) and `skill/a/b.md`",
            "- external: [z](https://example.com/a/b.md) and [anchor](#m1-links)",
            "- backticked relative: `../core/lifecycle.md`",
            "",
            "```markdown",
            "- in fence: [f](../core/lifecycle.md)",
            "```",
            "",
            "    - indented: [i](../core/lifecycle.md)",
        ]) + "\n")
        root = _tree(bp, "### TOOL-001: t\n\nx\n")
        _write(root / "commands/governance.md", "x")
        applied = ssc.apply_scenario_cards(root)
        self.assertEqual(applied["issues"], [], applied["issues"])
        index = json.loads((root / ssc.INDEX_PATH).read_text(encoding="utf-8"))
        card_id = next(entry["id"] for entry in index["cards"] if entry["source"] == BP)
        card = (root / ssc.CARDS_DIR / f"{card_id}.md").read_text(encoding="utf-8")
        self.assertIn("- relative: [lifecycle](core/lifecycle.md)", card)
        self.assertIn("- root-relative already: [x](commands/governance.md)", card)
        self.assertIn("- fragment: [e2e](project/e2e-test-project/README.md#fixture-plugin-files)", card)
        self.assertIn("- ledger: [plan](.governance/plan-tracker.md)", card)
        self.assertIn("- placeholder: [t](<id>/x.md) and `skill/a/b.md`", card)
        self.assertIn("- external: [z](https://example.com/a/b.md) and [anchor](#m1-links)", card)
        self.assertIn("- backticked relative: `core/lifecycle.md`", card)
        self.assertIn("```markdown\n- in fence: [f](../core/lifecycle.md)\n```", card)
        self.assertIn("    - indented: [i](../core/lifecycle.md)", card)
        self.assertEqual({entry["id"]: entry["rebased_links"] for entry in index["cards"] if entry["rebased_links"]},
                         {card_id: 3})
        self.assertEqual(ssc.check_scenario_cards(root)["issues"], [])


class CliTests(unittest.TestCase):
    def test_check_exit_contract_and_json_payload(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        clean = subprocess.run([sys.executable, "-I", str(INFRA / "sync_scenario_cards.py"), "--root", str(REPO),
                                "--fail-on-issues", "--format", "json"], capture_output=True, text=True,
                               encoding="utf-8", env=env)
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        payload = json.loads(clean.stdout)
        self.assertEqual(payload["schema"], "scenario-cards/1")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["cards"], len(json.loads((REPO / ssc.INDEX_PATH).read_text(encoding="utf-8"))["cards"]))
        root = _tree("## A. small\n\nok\n\n## B. big\n\n" + _big("B", 80) + "\n", "### TOOL-001: t\n\nx\n")
        dirty = subprocess.run([sys.executable, "-I", str(INFRA / "sync_scenario_cards.py"), "--root", str(root),
                                "--fail-on-issues"], capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(dirty.returncode, 1)
        self.assertIn("FAILED", dirty.stdout)
        report_only = subprocess.run([sys.executable, "-I", str(INFRA / "sync_scenario_cards.py"), "--root", str(root)],
                                     capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(report_only.returncode, 0)
        broken = _tree("## A. one\n\nalpha\n", "### TOOL-001: t\n\nx\n")
        (broken / ssc.MANIFEST_PATH).write_text("{}", encoding="utf-8")
        structural = subprocess.run([sys.executable, "-I", str(INFRA / "sync_scenario_cards.py"), "--root", str(broken)],
                                    capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(structural.returncode, 2)
        self.assertIn("ERROR:", structural.stderr)

    def test_dry_run_never_says_wrote(self):
        root = _tree("## A. one\n\nalpha\n", "### TOOL-001: t\n\nx\n")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        out = subprocess.run([sys.executable, str(INFRA / "sync_scenario_cards.py"), "--root", str(root), "--dry-run"],
                             capture_output=True, text=True, encoding="utf-8", env=env).stdout
        self.assertIn("would write", out)
        self.assertNotIn("wrote ", out)
        self.assertFalse((root / ssc.CARDS_DIR / "a.md").exists())


if __name__ == "__main__":
    unittest.main()
