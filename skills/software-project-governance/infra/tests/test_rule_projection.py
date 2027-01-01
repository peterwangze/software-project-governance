"""FEAT-151 / D5 — Markdown rule cards are the single authority; every other
copy is a generated projection (docs/architecture/governance-records-evolution-design.md
§5.3 form B, §7.3 D5).

Contract under test (``infra/sync_rule_projection.py``):

  * a card (``core/rules/<card>.md``) carries one or more anchor blocks ::
        <!-- spg-rule:<anchor> -->
        <verbatim lines>
        <!-- /spg-rule -->
  * a target file carries one slot per projection ::
        <!-- spg-projected:<card>/<anchor> -->
        <verbatim copy of the block>
        <!-- /spg-projection -->
  * ``core/rules/projections.json`` lists ``{id, target, card, anchor}`` —
    the "slot → card path + anchor" manifest of §7.3;
  * ``check_rule_projection`` is fail-closed: structural damage (missing /
    duplicate / orphan / unclosed slot, bad manifest) and content drift are
    issues; E2 additionally asserts that no block line of ANY card survives
    as a hand copy outside a slot anywhere on the scan surface — every
    manifest target plus the markdown of the product tree (the released rule
    references included; review R0 P1-1 / P2-2);
  * ``rule_projection_status`` (the ``check-injection-contract`` bridge) skips
    only a root that carries neither a manifest nor a rules directory — any
    such evidence with the cards gone is damage, never a silent skip (R0 P2-1);
  * ``apply_rule_projection`` rewrites drifted slots only, is idempotent,
    preserves the target's EOL form and refuses to write on structural issues;
  * entry files (``CLAUDE.md`` / ``AGENTS.md``) are reached through the
    existing ``sync_entry_projection`` renderer, never double-written.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rule_projection.py -v
"""

from __future__ import annotations

import importlib.util
import json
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

import sync_rule_projection as srp  # noqa: E402

_SKILL_REL = "skills/software-project-governance/SKILL.md"
_ROUTER_REL = "commands/router.md"
_INIT_REL = "commands/governance-init.md"
_OVERVIEW_REL = "commands/governance/overview.md"
_REFERENCE_REL = "skills/software-project-governance/references/some-reference.md"

_CARD_A = (
    "# Card A\n"
    "\n"
    "Prose around the anchors is never projected: 判定依据是文件路径，不是修改复杂度。\n"
    "\n"
    "<!-- spg-rule:rules -->\n"
    "- **不直接修改产品代码**：代码留给 Developer。\n"
    "- **任务通过 Agent 工具 spawn 角色 agent 执行**。\n"
    "<!-- /spg-rule -->\n"
    "\n"
    "More prose.\n"
    "\n"
    "<!-- spg-rule:summary -->\n"
    "判定依据是文件路径，不是修改复杂度。\n"
    "<!-- /spg-rule -->\n"
)

# A second card (a table-shaped rule) so tests can tell "every card's block
# lines" (the real index) from "the lines projected into the file at hand"
# (the R0 P2-2 defect).
_CARD_B = (
    "# Card B\n"
    "\n"
    "<!-- spg-rule:table -->\n"
    "| 路径模式 | 说明 |\n"
    "|---------|------|\n"
    "| `agents/**` | Agent 角色定义 |\n"
    "| `commands/**` | 用户斜杠命令 |\n"
    "<!-- /spg-rule -->\n"
)

_MANIFEST = {
    "schema_version": 1,
    "projections": [
        {"id": "skill/a-rules", "target": _SKILL_REL, "card": "card-a", "anchor": "rules"},
        {"id": "router/a-summary", "target": _ROUTER_REL, "card": "card-a", "anchor": "summary"},
        {"id": "init/a-rules", "target": _INIT_REL, "card": "card-a", "anchor": "rules"},
    ],
}


def _slot(card: str, anchor: str, body: str) -> str:
    return (f"<!-- spg-projected:{card}/{anchor} -->\n"
            f"{body}"
            f"<!-- /spg-projection -->\n")


def _write(path: Path, text: str, *, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)


def _canonical_init(slot_body: str) -> str:
    """A minimal Step 7 canonical source (same shape as the real file)."""
    return (
        "# governance-init\n"
        "\n"
        "### Step 7: 注入 governance bootstrap 到 agent 入口文件\n"
        "\n"
        "**lightweight profile 注入模板**：\n"
        "```markdown\n"
        "## Governance Bootstrap（由 software-project-governance 插件注入）\n"
        "\n"
        "> @bootstrap-version: 0.0.0\n"
        "\n"
        "### 每次会话第一动作\n"
        "\n"
        "轻量模板。\n"
        "```\n"
        "\n"
        "**standard profile 注入模板**：\n"
        "```markdown\n"
        "## Governance Bootstrap（强制）\n"
        "\n"
        "> @bootstrap-version: 0.0.0\n"
        "\n"
        "### Step 0: 确定双维度模式\n"
        "\n"
        + slot_body +
        "```\n"
        "\n"
        "**strict profile 注入模板**：\n"
        "```markdown\n"
        "### Strict Profile 强制规则\n"
        "\n"
        "适用的高风险动作由独立审查者检验。\n"
        "```\n"
        "\n"
        "**secondary-thin 注入模板**：\n"
        "```markdown\n"
        "## Governance Bootstrap（强制 — 次要平台入口薄指针）\n"
        "\n"
        "> @bootstrap-version: 0.0.0\n"
        "\n"
        "主入口 `{PRIMARY_ENTRY}` 承接完整规则。\n"
        "```\n"
        "\n"
        "### Step 8: Git 项目的提交保护\n"
    )


def _fixture(root: Path, *, skill_body: str | None = None, router_body: str | None = None,
             init_body: str | None = None) -> None:
    rules = root / srp.RULES_DIR
    _write(rules / "card-a.md", _CARD_A)
    _write(rules / "projections.json", json.dumps(_MANIFEST, ensure_ascii=False, indent=1) + "\n")
    blocks = srp.parse_card(_CARD_A)
    _write(root / _SKILL_REL,
           "# Skill\n\n## 铁律\n\n" + _slot("card-a", "rules", skill_body or blocks["rules"]))
    _write(root / _ROUTER_REL,
           "# Router\n\n### 判定\n\n" + _slot("card-a", "summary", router_body or blocks["summary"]))
    _write(root / _INIT_REL,
           _canonical_init(_slot("card-a", "rules", init_body or blocks["rules"])))


def _add_card_b(root: Path) -> None:
    """Second card ``card-b`` (anchor ``table``), projected into the overview
    only — so ``router.md`` carries none of its lines."""
    _write(root / srp.RULES_DIR / "card-b.md", _CARD_B)
    manifest_path = root / srp.RULES_DIR / "projections.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["projections"].append(
        {"id": "overview/b-table", "target": _OVERVIEW_REL, "card": "card-b", "anchor": "table"})
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _write(root / _OVERVIEW_REL,
           "# Overview\n\n## 边界\n\n" + _slot("card-b", "table", srp.parse_card(_CARD_B)["table"]))


def _issues(result: dict) -> list[str]:
    return result["issues"]


# ── card parsing ───────────────────────────────────────────────────────────

class CardParsingTests(unittest.TestCase):

    def test_extracts_every_anchor_block_verbatim(self):
        blocks = srp.parse_card(_CARD_A)
        self.assertEqual(list(blocks), ["rules", "summary"])
        self.assertEqual(blocks["rules"],
                         "- **不直接修改产品代码**：代码留给 Developer。\n"
                         "- **任务通过 Agent 工具 spawn 角色 agent 执行**。\n")
        self.assertEqual(blocks["summary"], "判定依据是文件路径，不是修改复杂度。\n")

    def test_block_ends_with_exactly_one_newline_and_leading_blanks_are_dropped(self):
        text = ("<!-- spg-rule:a -->\n\n\nline\n\n\n<!-- /spg-rule -->\n")
        self.assertEqual(srp.parse_card(text), {"a": "line\n"})

    def test_crlf_card_is_normalized_to_lf_blocks(self):
        text = "<!-- spg-rule:a -->\r\nline\r\n<!-- /spg-rule -->\r\n"
        self.assertEqual(srp.parse_card(text), {"a": "line\n"})

    def test_duplicate_anchor_id_fails_closed(self):
        text = "<!-- spg-rule:a -->\nx\n<!-- /spg-rule -->\n<!-- spg-rule:a -->\ny\n<!-- /spg-rule -->\n"
        with self.assertRaisesRegex(srp.RuleProjectionError, "duplicate anchor"):
            srp.parse_card(text)

    def test_unclosed_anchor_fails_closed(self):
        with self.assertRaisesRegex(srp.RuleProjectionError, "unclosed"):
            srp.parse_card("<!-- spg-rule:a -->\nx\n")

    def test_nested_anchor_fails_closed(self):
        text = "<!-- spg-rule:a -->\n<!-- spg-rule:b -->\nx\n<!-- /spg-rule -->\n<!-- /spg-rule -->\n"
        with self.assertRaisesRegex(srp.RuleProjectionError, "nested"):
            srp.parse_card(text)

    def test_empty_anchor_fails_closed(self):
        with self.assertRaisesRegex(srp.RuleProjectionError, "empty"):
            srp.parse_card("<!-- spg-rule:a -->\n<!-- /spg-rule -->\n")

    def test_close_marker_without_open_fails_closed(self):
        with self.assertRaisesRegex(srp.RuleProjectionError, "close marker"):
            srp.parse_card("x\n<!-- /spg-rule -->\n")

    def test_malformed_anchor_marker_is_not_an_anchor(self):
        # ``spg-rule:`` with an invalid id is left alone as prose (never a
        # half-parsed anchor); a well-formed one next to it still parses.
        text = "<!-- spg-rule:Bad Id -->\nnot an anchor\n<!-- spg-rule:ok -->\nx\n<!-- /spg-rule -->\n"
        self.assertEqual(srp.parse_card(text), {"ok": "x\n"})


# ── manifest ───────────────────────────────────────────────────────────────

class ManifestTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _fixture(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def _manifest_path(self) -> Path:
        return self.root / srp.RULES_DIR / "projections.json"

    def _rewrite(self, payload) -> None:
        self._manifest_path().write_text(json.dumps(payload), encoding="utf-8")

    def test_loads_cards_and_projections(self):
        loaded = srp.load_manifest(self.root)
        self.assertEqual([p["id"] for p in loaded["projections"]],
                         ["skill/a-rules", "router/a-summary", "init/a-rules"])
        self.assertEqual(list(loaded["cards"]["card-a"]), ["rules", "summary"])

    def test_missing_manifest_fails_closed(self):
        self._manifest_path().unlink()
        with self.assertRaisesRegex(srp.RuleProjectionError, "projections.json"):
            srp.load_manifest(self.root)

    def test_invalid_json_fails_closed(self):
        self._manifest_path().write_text("{not json", encoding="utf-8")
        with self.assertRaises(srp.RuleProjectionError):
            srp.load_manifest(self.root)

    def test_unsupported_schema_version_fails_closed(self):
        self._rewrite({**_MANIFEST, "schema_version": 2})
        with self.assertRaisesRegex(srp.RuleProjectionError, "schema_version"):
            srp.load_manifest(self.root)

    def test_duplicate_projection_id_fails_closed(self):
        projections = [dict(p) for p in _MANIFEST["projections"]]
        projections[2]["id"] = projections[0]["id"]
        self._rewrite({**_MANIFEST, "projections": projections})
        with self.assertRaisesRegex(srp.RuleProjectionError, "duplicate projection id"):
            srp.load_manifest(self.root)

    def test_unknown_card_fails_closed(self):
        projections = [dict(p) for p in _MANIFEST["projections"]]
        projections[0]["card"] = "ghost"
        self._rewrite({**_MANIFEST, "projections": projections})
        with self.assertRaisesRegex(srp.RuleProjectionError, "unknown card 'ghost'"):
            srp.load_manifest(self.root)

    def test_unknown_anchor_fails_closed(self):
        projections = [dict(p) for p in _MANIFEST["projections"]]
        projections[0]["anchor"] = "ghost"
        self._rewrite({**_MANIFEST, "projections": projections})
        with self.assertRaisesRegex(srp.RuleProjectionError, "card-a/ghost"):
            srp.load_manifest(self.root)

    def test_same_slot_key_may_be_listed_under_distinct_ids_with_distinct_tags(self):
        # governance-init.md carries one slot per Step 7 template; the
        # manifest inventories every slot, so the same (target, card, anchor)
        # may appear more than once — under distinct ids, each naming its slot.
        projections = [dict(p) for p in _MANIFEST["projections"]] + [
            {"id": "skill/a-rules-mirror", "target": _SKILL_REL, "card": "card-a", "anchor": "rules"}]
        self._rewrite({**_MANIFEST, "projections": projections})
        loaded = srp.load_manifest(self.root)
        self.assertEqual(len(loaded["projections"]), 4)

    def test_projection_record_shape_is_validated(self):
        for broken in (
            {"id": "x", "target": _SKILL_REL, "card": "card-a"},               # anchor missing
            {"id": "x", "target": "", "card": "card-a", "anchor": "rules"},    # empty target
            {"id": "x", "target": _SKILL_REL, "card": "../evil", "anchor": "rules"},  # not a card id
            {"target": _SKILL_REL, "card": "card-a", "anchor": "rules"},       # id missing
        ):
            with self.subTest(broken=broken):
                self._rewrite({**_MANIFEST, "projections": [broken]})
                with self.assertRaises(srp.RuleProjectionError):
                    srp.load_manifest(self.root)

    def test_card_files_not_referenced_by_any_projection_fail_closed(self):
        # The manifest is the complete inventory of the rules directory:
        # a card nobody projects is an orphan authority, not a rule.
        _write(self.root / srp.RULES_DIR / "orphan.md",
               "# Orphan\n\n<!-- spg-rule:x -->\ny\n<!-- /spg-rule -->\n")
        with self.assertRaisesRegex(srp.RuleProjectionError, "orphan.md"):
            srp.load_manifest(self.root)


# ── slot location ──────────────────────────────────────────────────────────

class SlotSpanTests(unittest.TestCase):

    def test_finds_every_slot_with_its_content_span(self):
        text = ("a\n" + _slot("card-a", "rules", "x\n") + "b\n"
                + _slot("card-a", "summary", "y\n"))
        spans = srp.slot_spans(text)
        self.assertEqual([(s["card"], s["anchor"]) for s in spans],
                         [("card-a", "rules"), ("card-a", "summary")])
        self.assertEqual([text[s["content_start"]:s["content_end"]] for s in spans], ["x\n", "y\n"])

    def test_crlf_targets_are_located_and_reported_in_lf(self):
        text = "a\r\n" + _slot("card-a", "rules", "x\n").replace("\n", "\r\n") + "b\r\n"
        spans = srp.slot_spans(text)
        self.assertEqual(len(spans), 1)
        norm = srp._normalize(text)
        self.assertEqual(norm[spans[0]["content_start"]:spans[0]["content_end"]], "x\n")

    def test_unclosed_slot_fails_closed(self):
        with self.assertRaisesRegex(srp.RuleProjectionError, "unclosed"):
            srp.slot_spans("<!-- spg-projected:a/b -->\nx\n")

    def test_nested_slot_fails_closed(self):
        text = ("<!-- spg-projected:a/b -->\n<!-- spg-projected:a/c -->\nx\n"
                "<!-- /spg-projection -->\n<!-- /spg-projection -->\n")
        with self.assertRaisesRegex(srp.RuleProjectionError, "nested"):
            srp.slot_spans(text)

    def test_dangling_close_marker_fails_closed(self):
        with self.assertRaisesRegex(srp.RuleProjectionError, "close marker"):
            srp.slot_spans("x\n<!-- /spg-projection -->\n")


# ── check / apply on a synthetic repo ──────────────────────────────────────

class CheckAndApplyTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.blocks = srp.parse_card(_CARD_A)

    def tearDown(self):
        self._tmp.cleanup()

    def _check(self) -> dict:
        return srp.check_rule_projection(self.root)

    def test_clean_fixture_passes_and_counts_every_projection(self):
        _fixture(self.root)
        result = self._check()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["projections_checked"], 3)
        self.assertEqual(result["cards"], 1)
        self.assertEqual({s["id"]: s["status"] for s in result["slots"]},
                         {"skill/a-rules": "ok", "router/a-summary": "ok", "init/a-rules": "ok"})

    def test_drift_is_reported_with_the_first_differing_line(self):
        _fixture(self.root, skill_body="- 被手改过的一行。\n")
        result = self._check()
        self.assertEqual(len(result["issues"]), 1)
        issue = result["issues"][0]
        self.assertIn(_SKILL_REL, issue)
        self.assertIn("card-a/rules", issue)
        self.assertIn("drift", issue)
        skill_slot = next(s for s in result["slots"] if s["id"] == "skill/a-rules")
        self.assertEqual(skill_slot["status"], "drift")
        self.assertTrue(all(s["status"] == "ok" for s in result["slots"] if s["id"] != "skill/a-rules"))

    def test_missing_slot_is_an_issue(self):
        _fixture(self.root)
        _write(self.root / _ROUTER_REL, "# Router\n\n判定依据是文件路径，不是修改复杂度。\n")
        result = self._check()
        self.assertTrue(any("slot missing" in issue and _ROUTER_REL in issue for issue in result["issues"]),
                        result["issues"])
        # The hand copy that replaced the slot is itself an E2 issue.
        self.assertTrue(any("hand copy" in issue and "line 3" in issue for issue in result["issues"]),
                        result["issues"])

    def test_slot_count_must_match_the_manifest_inventory(self):
        # The manifest inventories every slot; a second unlisted copy of a
        # slot is as much drift as a missing one.
        _fixture(self.root)
        slot = _slot("card-a", "rules", self.blocks["rules"])
        _write(self.root / _SKILL_REL, "# Skill\n" + slot + "\n" + slot)
        result = self._check()
        self.assertTrue(any("expected 1 slot(s) for card-a/rules, found 2" in issue for issue in result["issues"]),
                        result["issues"])

    def test_orphan_slot_is_an_issue(self):
        _fixture(self.root)
        _write(self.root / _ROUTER_REL,
               "# Router\n" + _slot("card-a", "rules", self.blocks["rules"]))
        result = self._check()
        self.assertTrue(any("not in projections.json" in issue for issue in result["issues"]),
                        result["issues"])

    def test_missing_target_is_an_issue(self):
        _fixture(self.root)
        (self.root / _ROUTER_REL).unlink()
        result = self._check()
        self.assertTrue(any("target file missing" in issue for issue in result["issues"]), result["issues"])

    def test_hand_copy_outside_any_slot_is_an_e2_issue_even_when_the_slot_is_correct(self):
        # E2 (§8.2): "成段的同义规则在几个文件里各存一份" must be 0 — a
        # correct slot does not excuse a second hand-typed copy next to it.
        _fixture(self.root)
        path = self.root / _SKILL_REL
        _write(path, path.read_text(encoding="utf-8")
               + "\n- **任务通过 Agent 工具 spawn 角色 agent 执行**。\n")
        result = self._check()
        self.assertTrue(any("hand copy" in issue and "line 10" in issue for issue in result["issues"]),
                        result["issues"])

    # ── E2 scan surface and index (review R0 P1-1 / P2-2) ──

    def test_hand_copy_index_covers_every_card_block_not_only_the_targets_own_projections(self):
        # router.md projects card-a/summary only. A line of card-b/table — a
        # card this target never projects — hand-copied into router.md is as
        # much an E2 duplicate as one of its own blocks.
        _fixture(self.root)
        _add_card_b(self.root)
        self.assertEqual(self._check()["issues"], [])
        path = self.root / _ROUTER_REL
        _write(path, path.read_text(encoding="utf-8") + "\n| `agents/**` | Agent 角色定义 |\n")
        issues = self._check()["issues"]
        self.assertEqual(len(issues), 1, issues)
        self.assertIn(_ROUTER_REL, issues[0])
        self.assertIn("hand copy of card-b/table", issues[0])
        self.assertIn("line 9", issues[0])

    def test_hand_copy_in_a_released_reference_outside_every_target_is_an_e2_issue(self):
        # The R0 P1-1 shape: a rule reference that is not a manifest target
        # keeps its own old copy of a card's table.
        _fixture(self.root)
        _add_card_b(self.root)
        _write(self.root / _REFERENCE_REL,
               "# Some reference\n\n## 旧表\n\n| `agents/**` | Agent 角色定义 |\n")
        issues = self._check()["issues"]
        self.assertEqual(len(issues), 1, issues)
        self.assertIn(_REFERENCE_REL, issues[0])
        self.assertIn("hand copy of card-b/table line 5", issues[0])

    def test_scan_surface_is_the_product_tree_only(self):
        # Governance records, design docs, the repository README and the e2e
        # mirror are not injection surfaces: a card line there is a quotation
        # (or a byte mirror guarded by check-projection-sync), not E2.
        _fixture(self.root)
        _add_card_b(self.root)
        row = "| `agents/**` | Agent 角色定义 |\n"
        for relative in (
            "README.md",
            "docs/design/a-design.md",
            ".governance/materials/FEAT-151/notes.md",
            "project/e2e-test-project/commands/router.md",
            "project/e2e-test-project/skills/software-project-governance/references/x.md",
        ):
            _write(self.root / relative, "# Quotation\n\n" + row)
        self.assertEqual(self._check()["issues"], [])

    def test_md_templates_of_the_product_tree_are_scanned(self):
        # Host templates (dsh AGENTS template, persona) are injection surfaces.
        _fixture(self.root)
        _add_card_b(self.root)
        _write(self.root / "adapters/dsh/AGENTS.md.template", "# Template\n\n| `agents/**` | Agent 角色定义 |\n")
        issues = self._check()["issues"]
        self.assertEqual(len(issues), 1, issues)
        self.assertIn("adapters/dsh/AGENTS.md.template", issues[0])

    def test_tests_and_fixtures_directories_are_not_scanned(self):
        # Fixtures may legitimately carry a rule line (negative samples).
        _fixture(self.root)
        _add_card_b(self.root)
        for relative in (
            "skills/software-project-governance/infra/tests/samples/negative.md",
            "skills/software-project-governance/infra/fixtures/samples/negative.md",
        ):
            _write(self.root / relative, "| `agents/**` | Agent 角色定义 |\n")
        self.assertEqual(self._check()["issues"], [])

    def test_table_header_rows_are_not_hand_copies(self):
        # ``| 路径模式 | 说明 |`` is table structure, not a rule: a reference
        # that happens to use the same two column names is clean.
        _fixture(self.root)
        _add_card_b(self.root)
        _write(self.root / _REFERENCE_REL,
               "# Reference\n\n| 路径模式 | 说明 |\n|---------|------|\n| `x/**` | 自己的表 |\n")
        self.assertEqual(self._check()["issues"], [])

    def test_slot_marker_in_a_file_the_manifest_does_not_list_is_an_orphan(self):
        # The manifest inventories EVERY slot: a well-formed slot in a product
        # file that is not a target is an unchecked projection.
        _fixture(self.root)
        _write(self.root / _REFERENCE_REL,
               "# Reference\n\n" + _slot("card-a", "rules", self.blocks["rules"]))
        result = self._check()
        self.assertTrue(any("does not list as a target" in issue for issue in result["structural_issues"]),
                        result["issues"])

    def test_unreadable_scan_file_fails_closed(self):
        _fixture(self.root)
        (self.root / _REFERENCE_REL).parent.mkdir(parents=True, exist_ok=True)
        (self.root / _REFERENCE_REL).write_bytes(b"# Broken \xff\xfe\n\n")
        result = self._check()
        self.assertTrue(any("cannot read" in issue and _REFERENCE_REL in issue
                            for issue in result["structural_issues"]), result["issues"])

    def test_result_exposes_the_hand_copy_findings_and_the_scan_size(self):
        _fixture(self.root)
        _add_card_b(self.root)
        clean = self._check()
        self.assertEqual(clean["hand_copies"], [])
        self.assertEqual(clean["scanned_files"], 4)   # 3 targets + card-b's overview
        _write(self.root / _REFERENCE_REL, "# Reference\n\n| `agents/**` | Agent 角色定义 |\n")
        dirty = self._check()
        self.assertEqual(len(dirty["hand_copies"]), 1)
        self.assertEqual(dirty["scanned_files"], 5)

    def test_structural_slot_damage_takes_precedence_over_content_comparison(self):
        _fixture(self.root, skill_body="garbage\n")
        path = self.root / _SKILL_REL
        _write(path, "<!-- spg-projected:card-a/rules -->\n" + path.read_text(encoding="utf-8"))
        result = self._check()
        self.assertTrue(any("unclosed" in issue or "nested" in issue for issue in result["issues"]),
                        result["issues"])

    def test_slot_in_canonical_source_must_reach_a_rendered_entry_template(self):
        # CLAUDE.md / AGENTS.md are rendered from governance-init.md; a slot
        # parked outside every Step 7 fence would never reach an entry file.
        _fixture(self.root)
        path = self.root / _INIT_REL
        slot = _slot("card-a", "rules", self.blocks["rules"])
        _write(path, _canonical_init("").replace("### Step 8", slot + "\n### Step 8"))
        result = self._check()
        self.assertTrue(any("sits outside every Step 7 injection template" in issue
                            for issue in result["structural_issues"]), result["issues"])
        # Pure drift inside a fence, by contrast, is never structural.
        _fixture(self.root, init_body="stale\n")
        self.assertEqual(self._check()["structural_issues"], [])

    def test_check_never_writes(self):
        _fixture(self.root, skill_body="stale\n")
        path = self.root / _SKILL_REL
        before = path.read_bytes()
        self._check()
        self.assertEqual(path.read_bytes(), before)

    # ── apply ──

    def test_apply_rewrites_only_drifted_slots_and_is_idempotent(self):
        _fixture(self.root, skill_body="stale\n")
        skill, router = self.root / _SKILL_REL, self.root / _ROUTER_REL
        router_before = router.read_bytes()
        result = srp.apply_rule_projection(self.root, sync_entries=False)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["applied"], [_SKILL_REL])
        self.assertEqual(result["unchanged"], [_INIT_REL, _ROUTER_REL])
        self.assertEqual(router.read_bytes(), router_before)
        self.assertEqual(self._check()["issues"], [])
        again = srp.apply_rule_projection(self.root, sync_entries=False)
        self.assertEqual(again["applied"], [])
        self.assertEqual(sorted(again["unchanged"]), sorted([_SKILL_REL, _INIT_REL, _ROUTER_REL]))

    def test_apply_refuses_to_write_on_structural_issues(self):
        _fixture(self.root, skill_body="stale\n")
        (self.root / _ROUTER_REL).unlink()
        skill = self.root / _SKILL_REL
        before = skill.read_bytes()
        result = srp.apply_rule_projection(self.root, sync_entries=False)
        self.assertTrue(result["issues"])
        self.assertEqual(result["applied"], [])
        self.assertEqual(skill.read_bytes(), before)

    def test_apply_dry_run_plans_without_touching_the_filesystem(self):
        _fixture(self.root, skill_body="stale\n")
        skill = self.root / _SKILL_REL
        before = skill.read_bytes()
        result = srp.apply_rule_projection(self.root, dry_run=True, sync_entries=False)
        self.assertEqual(result["applied"], [_SKILL_REL])
        self.assertTrue(result["dry_run"])
        self.assertEqual(skill.read_bytes(), before)

    def test_apply_preserves_crlf_targets(self):
        _fixture(self.root, skill_body="stale\r\n")
        skill = self.root / _SKILL_REL
        _write(skill, skill.read_text(encoding="utf-8"), newline="\r\n")
        self.assertIn(b"\r\n", skill.read_bytes())
        srp.apply_rule_projection(self.root, sync_entries=False)
        raw = skill.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), "mixed EOL after apply")
        self.assertEqual(self._check()["issues"], [])

    def test_apply_with_sync_entries_regenerates_entry_files_from_the_canonical_source(self):
        _fixture(self.root, init_body="stale\n")
        (self.root / "CLAUDE.md").write_text("# Claude Code 项目指引\n", encoding="utf-8")
        result = srp.apply_rule_projection(self.root, sync_entries=True)
        self.assertEqual(result["issues"], [])
        self.assertIn(_INIT_REL, result["applied"])
        claude = (self.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("## Governance Bootstrap（强制）", claude)
        self.assertIn(self.blocks["rules"], claude)
        self.assertEqual(self._check()["issues"], [])


# ── check-injection-contract bridge (review R0 P2-1) ───────────────────────

class RuleProjectionStatusTests(unittest.TestCase):
    """``rule_projection_status`` skips only a root that carries no trace of
    the rule-card system; any evidence (manifest, rules directory) with the
    cards missing is damage and fails closed."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_root_without_cards_or_manifest_is_disclosed_as_skipped(self):
        status = srp.rule_projection_status(self.root)
        self.assertEqual(status["issues"], [])
        self.assertEqual(status["structural_issues"], [])
        self.assertIn("skipped", status)

    def test_manifest_without_cards_fails_closed(self):
        # Every card gone (broken install, over-eager cleanup) while the
        # manifest stays: the projection gate must not go quiet.
        _fixture(self.root)
        (self.root / srp.RULES_DIR / "card-a.md").unlink()
        status = srp.rule_projection_status(self.root)
        self.assertNotIn("skipped", status)
        self.assertTrue(status["structural_issues"])
        self.assertTrue(any("unknown card" in issue for issue in status["issues"]), status["issues"])

    def test_manifest_without_rules_directory_fails_closed(self):
        _fixture(self.root)
        manifest = (self.root / srp.MANIFEST_PATH).read_text(encoding="utf-8")
        shutil.rmtree(self.root / srp.RULES_DIR)
        (self.root / srp.MANIFEST_PATH).parent.mkdir(parents=True)
        (self.root / srp.MANIFEST_PATH).write_text(manifest, encoding="utf-8")
        status = srp.rule_projection_status(self.root)
        self.assertNotIn("skipped", status)
        self.assertTrue(status["structural_issues"])

    def test_emptied_rules_directory_without_manifest_fails_closed(self):
        (self.root / srp.RULES_DIR).mkdir(parents=True)
        status = srp.rule_projection_status(self.root)
        self.assertNotIn("skipped", status)
        self.assertTrue(any("manifest missing" in issue for issue in status["issues"]), status["issues"])

    def test_cards_without_manifest_still_fail_closed(self):
        # The pre-existing branch, pinned next to the new ones.
        rules = self.root / srp.RULES_DIR
        _write(rules / "x.md", "<!-- spg-rule:a -->\ny\n<!-- /spg-rule -->\n")
        status = srp.rule_projection_status(self.root)
        self.assertNotIn("skipped", status)
        self.assertTrue(any("manifest missing" in issue for issue in status["issues"]), status["issues"])

    def test_injection_contract_bridge_fails_when_the_cards_are_gone(self):
        import repository_projection as rp
        # The anchor surfaces plus every projection target, then the cards:
        # a complete (if minimal) root the bridge must pass on.
        relative_files = set(rp.INJECTION_CONTRACT_ANCHORS)
        relative_files.update(p["target"] for p in srp.load_manifest(_REPO_ROOT)["projections"])
        for relative in sorted(relative_files):
            source = _REPO_ROOT / relative
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
        shutil.copytree(_REPO_ROOT / srp.RULES_DIR, self.root / srp.RULES_DIR)
        result = rp.check_injection_contract(self.root)
        self.assertEqual(result["issues"], [])
        self.assertNotIn("skipped", result["rule_projection"])
        for card in (self.root / srp.RULES_DIR).glob("*.md"):
            card.unlink()
        result = rp.check_injection_contract(self.root)
        self.assertTrue(any("rule projection:" in issue for issue in result["issues"]), result["issues"])
        self.assertNotIn("skipped", result["rule_projection"])


# ── CLI ────────────────────────────────────────────────────────────────────

class CliTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *args: str) -> tuple[int, str]:
        proc = subprocess.run(
            # ``-I`` (FIX-556 entry discipline): the script dir is not on sys.path,
        # so the entry must re-add it itself before importing a sibling.
            [sys.executable, "-I", str(_INFRA_DIR / "sync_rule_projection.py"), "--root", str(self.root), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        return proc.returncode, proc.stdout + proc.stderr

    def test_check_mode_exits_zero_on_a_clean_tree(self):
        _fixture(self.root)
        code, out = self._run("--fail-on-issues")
        self.assertEqual(code, 0, out)
        self.assertIn("PASSED", out)

    def test_check_mode_exits_one_on_drift_without_writing(self):
        _fixture(self.root, skill_body="stale\n")
        skill = self.root / _SKILL_REL
        before = skill.read_bytes()
        code, out = self._run("--fail-on-issues")
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED", out)
        self.assertIn("drift", out)
        self.assertEqual(skill.read_bytes(), before)

    def test_without_fail_on_issues_a_failed_check_still_exits_zero_but_reports_failed(self):
        _fixture(self.root, skill_body="stale\n")
        code, out = self._run()
        self.assertEqual(code, 0, out)
        self.assertIn("FAILED", out)

    def test_json_envelope_is_machine_readable(self):
        _fixture(self.root)
        code, out = self._run("--format", "json", "--fail-on-issues")
        self.assertEqual(code, 0, out)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["issues"], [])
        self.assertEqual(payload["projections_checked"], 3)

    def test_write_then_check_is_green(self):
        _fixture(self.root, skill_body="stale\n", router_body="stale\n")
        code, out = self._run("--write", "--no-entry-sync")
        self.assertEqual(code, 0, out)
        self.assertIn("wrote", out)
        code, out = self._run("--fail-on-issues")
        self.assertEqual(code, 0, out)

    def test_dry_run_reports_what_it_would_write_and_never_says_wrote(self):
        _fixture(self.root, skill_body="stale\n")
        skill = self.root / _SKILL_REL
        code, out = self._run("--dry-run", "--no-entry-sync")
        self.assertEqual(code, 0, out)
        self.assertIn("would write", out)
        self.assertIn(_SKILL_REL, out)
        self.assertNotIn("  wrote ", out)
        self.assertIn(b"stale", skill.read_bytes())

    def test_broken_manifest_exits_two(self):
        _fixture(self.root)
        (self.root / srp.RULES_DIR / "projections.json").unlink()
        code, out = self._run("--fail-on-issues")
        self.assertEqual(code, 2, out)
        self.assertIn("projections.json", out)


# ── the real repository ────────────────────────────────────────────────────

class RepositoryProjectionTests(unittest.TestCase):
    """The shipped cards, manifest and targets satisfy the D5 contract."""

    @classmethod
    def setUpClass(cls):
        cls.result = srp.check_rule_projection(_REPO_ROOT)
        cls.manifest = srp.load_manifest(_REPO_ROOT)

    def test_every_projection_slot_is_a_verbatim_copy_of_its_card_anchor(self):
        self.assertEqual(self.result["issues"], [])
        self.assertGreaterEqual(self.result["projections_checked"], 10)
        self.assertEqual(len(self.result["slots"]), self.result["projections_checked"])

    def test_no_card_block_line_survives_as_a_hand_copy_anywhere_on_the_product_tree(self):
        # E2 over the whole scan surface (review R0 P1-1 / P2-2): the four
        # baseline groups are generated projections AND no released
        # reference keeps an old hand copy of a card block beside them.
        self.assertEqual(self.result["hand_copies"], [])
        self.assertGreaterEqual(self.result["scanned_files"], 100)

    def test_scan_surface_covers_every_target_and_the_released_rule_references(self):
        scanned = {path.as_posix() for path in srp.hand_copy_scan_files(_REPO_ROOT)}
        for target in {p["target"] for p in self.manifest["projections"]}:
            self.assertIn(target, scanned)
        # Released references carrying the long form of card rules, and the
        # host templates: in the surface, so a copy there is found.
        for relative in (
            "skills/software-project-governance/references/interaction-boundary.md",
            "skills/software-project-governance/references/behavior-contract-details.md",
            "skills/software-project-governance/references/behavior-protocol.md",
            "adapters/dsh/AGENTS.md.template",
        ):
            self.assertIn(relative, scanned)
        # Not injection surfaces: rendered entries (check-entry-bootstrap-sync),
        # the byte mirrors (check-projection-sync), repository README.
        for relative in ("AGENTS.md", "CLAUDE.md", "README.md",
                         "project/e2e-test-project/commands/governance.md"):
            self.assertNotIn(relative, scanned)

    def test_interaction_boundary_product_code_section_is_a_pointer_to_the_card(self):
        # R0 P1-1: the released reference used to keep its own (stale) copy of
        # the product-code / governance-record table. It now points at the
        # card and its projections and carries no table of its own.
        path = _REPO_ROOT / "skills/software-project-governance/references/interaction-boundary.md"
        lines = path.read_text(encoding="utf-8").splitlines()
        start = lines.index("## 产品代码修改权限")
        body = []
        for line in lines[start + 1:]:
            if line.startswith("## "):
                break
            body.append(line)
        text = "\n".join(body)
        self.assertFalse([line for line in body if line.lstrip().startswith("|")],
                         "the boundary table is hand-copied next to its card")
        # Names the authority (card) and where its projection is read (the
        # entry section). The card is named by directory + stem on purpose: a
        # full card path here would close a reference cycle through the
        # card's own "see overview / behavior-protocol" pointers
        # (check-cross-references).
        self.assertIn("`core/rules/`", text)
        self.assertIn("product-vs-governance-boundary", text)
        self.assertIn("唯一权威源", text)
        self.assertIn("`skills/software-project-governance/SKILL.md`「产品代码 vs 治理记录边界」节", text)
        for stale in ("infra/hooks/**", "skills/stage-*/**", "skills/*-review/**"):
            self.assertNotIn(stale, text)

    def test_contract_details_do_not_restate_the_card_items(self):
        # C5 / C6 of behavior-contract-details.md were the bare items 5 / 6 of
        # the card (those two have no extra detail); they are pointers now.
        details = (_REPO_ROOT / "skills/software-project-governance/references/"
                   "behavior-contract-details.md").read_text(encoding="utf-8")
        for line in self.manifest["cards"]["behavior-contract"]["items"].splitlines():
            if len(line.strip()) >= 12:
                self.assertNotIn(line, details)

    def test_the_six_named_slot_files_of_the_design_are_all_projection_targets(self):
        targets = {p["target"] for p in self.manifest["projections"]}
        for target in (
            "skills/software-project-governance/SKILL.md",
            "commands/governance.md",
            "commands/governance/overview.md",
            "commands/governance-init.md",  # canonical source of CLAUDE.md / AGENTS.md
            "agent-presets/governance/persona.md.template",
        ):
            self.assertIn(target, targets)

    def test_cards_live_in_core_rules_and_manifest_records_card_path_plus_anchor(self):
        rules_dir = _REPO_ROOT / srp.RULES_DIR
        card_files = sorted(p.stem for p in rules_dir.glob("*.md"))
        projected_cards = sorted({p["card"] for p in self.manifest["projections"]})
        self.assertEqual(card_files, projected_cards)
        for projection in self.manifest["projections"]:
            self.assertTrue((rules_dir / f"{projection['card']}.md").is_file())
            self.assertIn(projection["anchor"], self.manifest["cards"][projection["card"]])

    def test_four_baseline_duplicate_groups_are_generated_projections(self):
        by_slot = {(p["target"], p["card"], p["anchor"]) for p in self.manifest["projections"]}
        skill = "skills/software-project-governance/SKILL.md"
        router = "commands/governance.md"
        overview = "commands/governance/overview.md"
        # (1) 铁律: SKILL.md ↔ governance.md — the five core rules are one
        #     anchor on both surfaces; the lock / independent-review rules are
        #     a second anchor on SKILL.md only (router stays within 12KB).
        for target in (skill, router):
            self.assertIn((target, "coordinator-iron-rules", "core"), by_slot)
        self.assertIn((skill, "coordinator-iron-rules", "extended"), by_slot)
        self.assertNotIn((router, "coordinator-iron-rules", "extended"), by_slot)
        # (2) 产品代码 vs 治理记录边界: SKILL.md ↔ governance.md ↔ overview.md
        # FEAT-152 / D6 (P11): the D5 layout projected the full path table into
        # SKILL.md as well; the entry-is-a-map budget (design §7.3 E1) keeps
        # the compact summary + rules in SKILL.md and the full table in the
        # on-demand overview.md (the summary points to it). The single
        # authority and one-to-one slot mapping are unchanged.
        self.assertIn((router, "product-vs-governance-boundary", "summary"), by_slot)
        self.assertIn((skill, "product-vs-governance-boundary", "summary"), by_slot)
        self.assertIn((overview, "product-vs-governance-boundary", "table"), by_slot)
        for target in (skill, overview):
            self.assertIn((target, "product-vs-governance-boundary", "rules"), by_slot)
        # (3) 交互规则: governance.md ↔ overview.md — shared core on both, the
        #     two long contract bullets on overview.md only.
        for target in (router, overview):
            self.assertIn((target, "interaction-rules", "core"), by_slot)
        self.assertIn((overview, "interaction-rules", "details"), by_slot)
        self.assertNotIn((router, "interaction-rules", "details"), by_slot)
        # (4) 关键行为契约十一条: SKILL.md (items) / persona (persona) / entry templates (entry)
        self.assertIn((skill, "behavior-contract", "items"), by_slot)
        self.assertIn(("agent-presets/governance/persona.md.template", "behavior-contract", "persona"), by_slot)
        self.assertIn(("commands/governance-init.md", "behavior-contract", "entry"), by_slot)
        # No rule line appears in two anchors of one card (the split is by
        # audience, not a second copy of the same text).
        for card, anchors in self.manifest["cards"].items():
            seen = {}
            for anchor, block in anchors.items():
                for line in block.splitlines():
                    if len(line.strip()) < 12:
                        continue
                    # The same line may recur inside ONE anchor (two tables
                    # share a header); it must never recur across anchors.
                    if line in seen and seen[line] != anchor:
                        self.fail(f"{card}: {anchor!r} repeats a line from {seen[line]!r}: {line!r}")
                    seen[line] = anchor

    def test_resident_checklist_k1_k2_k4_anchors_are_projected_into_every_entry_template(self):
        from sync_entry_projection import extract_canonical_templates
        templates = extract_canonical_templates(
            (_REPO_ROOT / "commands/governance-init.md").read_text(encoding="utf-8"))
        for profile, section in templates.items():
            with self.subTest(profile=profile):
                self.assertIn("项目质量原则", section)        # K-1
                self.assertIn("resolved_root_ok", section)    # K-2
                self.assertIn("发布须有用户授权", section)      # K-4

    def test_anchor_blocks_are_short_enough_to_stay_resident(self):
        # §7.3: "常驻硬门 6,200 tok 不变，清单必须以锚点形式保持简短" — the
        # resident-checklist cards carry a single compact line each.
        for card in ("resident-project-principles", "resident-release-authorization"):
            for anchor, block in self.manifest["cards"][card].items():
                with self.subTest(card=card, anchor=anchor):
                    self.assertLessEqual(len(block.encode("utf-8")), 240)
                    self.assertEqual(len(block.splitlines()), 1)

    @unittest.skipUnless(
        importlib.util.find_spec("markdown_it") is not None,
        "markdown-it-py is only installed in the 3.11 CI job",
    )
    def test_skill_md_contract_section_is_still_the_pinned_eleven_clause_section(self):
        import hashlib
        import re
        fixture = json.loads(
            (_INFRA_DIR / "fixtures" / "m0" / "manifest.json").read_text(encoding="utf-8"))
        pin = next(s for s in fixture["pin_revision"]["sources"] if s["path"].endswith("/SKILL.md"))
        text = (_REPO_ROOT / pin["path"]).read_text(encoding="utf-8")
        sys.path.insert(0, str(_HERE))
        from tests.test_contracts import _pinned_source_text
        section = _pinned_source_text(pin, text)
        self.assertEqual(
            [int(m.group(1)) for line in section.splitlines() if (m := re.match(r"^(\d+)\. \*\*", line))],
            list(range(1, 12)))
        self.assertEqual(hashlib.sha256(section.encode("utf-8")).hexdigest(), pin["content_sha256"])

    def test_injection_contract_check_carries_the_rule_projection_result(self):
        import repository_projection as rp
        result = rp.check_injection_contract(_REPO_ROOT)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["rule_projection"]["issues"], [])
        self.assertEqual(result["rule_projection"]["projections_checked"],
                         self.result["projections_checked"])
        # K-1 / K-2 / K-4 anchors are registered on the canonical entry source (§7.3).
        self.assertIn("commands/governance-init.md", rp.INJECTION_CONTRACT_ANCHORS)
        for anchor in ("下一步导航", "resolved_root_ok", "项目质量原则", "发布须有用户授权"):
            self.assertIn(anchor, rp.INJECTION_CONTRACT_ANCHORS["commands/governance-init.md"])

    def test_injection_contract_check_fails_closed_when_a_projection_drifts(self):
        import repository_projection as rp
        original = srp.check_rule_projection

        def drifted(root=None, **_kwargs):
            payload = original(root, **_kwargs)
            payload["issues"] = ["skills/x.md: projection drift (card-a/rules)"]
            return payload

        saved = srp.check_rule_projection
        srp.check_rule_projection = drifted
        try:
            result = rp.check_injection_contract(_REPO_ROOT)
        finally:
            srp.check_rule_projection = saved
        self.assertTrue(any("skills/x.md: projection drift (card-a/rules)" in issue
                            for issue in result["issues"]), result["issues"])

    def test_injection_contract_check_discloses_a_cardless_root_instead_of_failing(self):
        # The injection-contract fixtures copy the five anchor surfaces only;
        # with no card and no manifest there is nothing to project — disclosed
        # as skipped, never a silent pass and never a crash.
        import tempfile
        import repository_projection as rp
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relative in rp.INJECTION_CONTRACT_ANCHORS:
                source = _REPO_ROOT / relative
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            result = rp.check_injection_contract(root)
            self.assertEqual(result["issues"], [])
            self.assertIn("skipped", result["rule_projection"])
            # Cards without a manifest, by contrast, fail closed.
            cards = root / srp.RULES_DIR
            cards.mkdir(parents=True)
            (cards / "x.md").write_text("<!-- spg-rule:a -->\ny\n<!-- /spg-rule -->\n", encoding="utf-8")
            result = rp.check_injection_contract(root)
            self.assertTrue(any("rule projection:" in issue for issue in result["issues"]), result["issues"])


if __name__ == "__main__":
    unittest.main()
