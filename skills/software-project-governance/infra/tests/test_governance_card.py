"""FEAT-152 / D6 — ``governance-card``: the ≤ 4,096 B card lookup return.

Design §7.3: "a single return is ≤ 4,096 bytes — the existing ``loop_materials``
cap". Covers id / parent / keyword resolution, the budget on every return path
(JSON and worst-case CRLF text), fail-closed on a missing or corrupt index, and
the CLI exit contract.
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

import governance_card as gc  # noqa: E402
import sync_scenario_cards as ssc  # noqa: E402


def _cards_root(tmp: str, *, index_payload=None, with_manifest=True) -> Path:
    root = Path(tmp)
    directory = root / ssc.CARDS_DIR
    directory.mkdir(parents=True)
    if with_manifest:
        (directory / "manifest.json").write_text("{}", encoding="utf-8")
    cards = index_payload if index_payload is not None else {
        "schema_version": 1, "budget_tokens": 2000, "card_count": 3, "max_card_tokens": 900,
        "cards": [
            {"id": "m7-4", "title": "M7.4 任务完成协议", "path": (ssc.CARDS_DIR / "m7-4.md").as_posix(),
             "source": "bp.md", "lines": [10, 12], "parent": None, "children": ["m7-4-1"],
             "tokens": 300, "bytes": 900, "sha256_16": "a" * 16},
            {"id": "m7-4-1", "title": "M7.4 审查触达", "path": (ssc.CARDS_DIR / "m7-4-1.md").as_posix(),
             "source": "bp.md", "lines": [13, 30], "parent": "m7-4", "children": [],
             "tokens": 900, "bytes": 3000, "sha256_16": "b" * 16},
            {"id": "tool-055", "title": "TOOL-055：注入面体积预算门禁", "path": (ssc.CARDS_DIR / "tool-055.md").as_posix(),
             "source": "TOOLS.md", "lines": [563, 576], "parent": None, "children": [],
             "tokens": 800, "bytes": 2500, "sha256_16": "c" * 16},
        ]}
    for entry in cards["cards"]:
        (root / entry["path"]).write_text(
            f"<!-- spg-card {entry['id']} -->\nbody of {entry['id']} injection budget check 注入面 预算 门禁\n",
            encoding="utf-8")
    (directory / "index.json").write_text(json.dumps(cards, ensure_ascii=False), encoding="utf-8")
    return root


class QueryTests(unittest.TestCase):
    def test_query_terms_ascii_and_cjk_bigrams(self):
        self.assertEqual(gc.query_terms("M7.4"), ["m7-4"])
        self.assertEqual(gc.query_terms("TOOL-055"), ["tool-055"])
        self.assertEqual(gc.query_terms("injection budget"), ["injection", "budget"])
        self.assertEqual(gc.query_terms("换路径 出口"), ["换路", "路径", "出口"])
        self.assertEqual(gc.normalize_id("M7.4"), "m7-4")
        self.assertEqual(gc.normalize_id("tool_055"), "tool-055")


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.root = _cards_root(tempfile.mkdtemp(prefix="spg-card-lookup-"))
        self.index = gc.load_card_index(self.root)
        self.contents = gc._card_contents(self.root, self.index)

    def _lookup(self, query, **kw):
        return gc.lookup(self.root, query, index=self.index, contents=self.contents, **kw)

    def test_exact_id_and_parent_listing(self):
        hit = self._lookup("M7.4-1")
        self.assertEqual([c["id"] for c in hit["cards"]], ["m7-4-1"])
        self.assertEqual(hit["cards"][0]["path"], (ssc.CARDS_DIR / "m7-4-1.md").as_posix())
        parent = self._lookup("M7.4")
        self.assertEqual([c["id"] for c in parent["cards"]], ["m7-4", "m7-4-1"])
        self.assertEqual(parent["total_matches"], 2)
        self.assertNotIn("truncated", parent)

    def test_keyword_match_prefers_the_card_matching_every_term(self):
        hit = self._lookup("injection budget")
        self.assertEqual([c["id"] for c in hit["cards"]], ["tool-055", "m7-4", "m7-4-1"])
        # All fixture bodies share the CJK terms; the title hit ranks first.
        hit = self._lookup("注入面")
        self.assertEqual(hit["cards"][0]["id"], "tool-055")
        self.assertEqual(hit["total_matches"], 3)

    def test_no_match_is_an_explicit_empty_not_an_error(self):
        hit = self._lookup("zzz-nothing")
        self.assertEqual(hit["status"], gc.STATUS_OK)
        self.assertEqual(hit["cards"], [])
        self.assertIn("No card matched", hit["next"])

    def test_limit_is_normalized(self):
        self.assertEqual(gc.normalize_limit(0), gc.DEFAULT_LIMIT)
        self.assertEqual(gc.normalize_limit("x"), gc.DEFAULT_LIMIT)
        self.assertEqual(gc.normalize_limit(99), gc.MAX_LIMIT)
        self.assertEqual(gc.normalize_limit(2), 2)

    def test_every_return_is_within_budget_json_and_text(self):
        big = dict(self.index)
        big["cards"] = [dict(entry, id=f"c{i:03d}", title=f"卡片 {i} " + "很长的标题" * 12,
                             path=(ssc.CARDS_DIR / f"c{i:03d}.md").as_posix(), children=[], parent=None)
                        for i, entry in enumerate([*self.index["cards"]] * 40)]
        for entry in big["cards"]:
            (self.root / entry["path"]).write_text("x", encoding="utf-8")
        contents = {entry["id"]: "卡片" for entry in big["cards"]}
        for query in ("M7.4", "卡片", "injection budget", "zzz", "a" * 250):
            for limit in (1, 5, 10):
                payload = gc._enforce_budget(gc.lookup(self.root, query, limit=limit, index=big, contents=contents))
                self.assertLessEqual(gc.payload_bytes(payload), gc.PAYLOAD_BYTES_LIMIT, (query, limit))
                text = gc.format_text(payload)
                self.assertLessEqual(gc._stdout_text_bytes(text), gc.MAX_STDOUT_BYTES, (query, limit))
                self.assertEqual(payload["schema"], gc.CARD_SCHEMA)
        truncated = gc._enforce_budget(gc.lookup(self.root, "卡片", limit=5, index=big, contents=contents))
        self.assertTrue(truncated["truncated"])
        self.assertEqual(truncated["count"], 5)
        self.assertGreater(truncated["omitted"], 0)


class FailClosedTests(unittest.TestCase):
    def test_missing_index_or_manifest_is_cards_unavailable(self):
        root = Path(tempfile.mkdtemp(prefix="spg-card-missing-"))
        payload = gc.lookup(root, "M7.4")
        self.assertEqual(payload["status"], gc.STATUS_CARDS_UNAVAILABLE)
        self.assertIn("sync_scenario_cards.py --write", payload["remedy"])
        self.assertEqual(payload["cards"], [])
        self.assertLessEqual(gc.payload_bytes(gc._enforce_budget(payload)), gc.PAYLOAD_BYTES_LIMIT)

    def test_manifest_without_index_is_unavailable(self):
        root = Path(tempfile.mkdtemp(prefix="spg-card-noindex-"))
        (root / ssc.CARDS_DIR).mkdir(parents=True)
        (root / ssc.CARDS_DIR / "manifest.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(gc.CardIndexError):
            gc.load_card_index(root)

    def test_corrupt_or_empty_index_is_unavailable(self):
        for payload in ("{not json", '{"schema_version": 1, "cards": []}',
                        '{"schema_version": 2, "cards": [{"id": "a", "title": "t", "path": "p", "source": "s"}]}',
                        '{"schema_version": 1, "cards": [{"id": "Bad Id", "title": "t", "path": "p", "source": "s"}]}'):
            root = Path(tempfile.mkdtemp(prefix="spg-card-corrupt-"))
            (root / ssc.CARDS_DIR).mkdir(parents=True)
            (root / ssc.CARDS_DIR / "manifest.json").write_text("{}", encoding="utf-8")
            (root / ssc.CARDS_DIR / "index.json").write_text(payload, encoding="utf-8")
            with self.subTest(payload=payload), self.assertRaises(gc.CardIndexError):
                gc.load_card_index(root)

    def test_real_tree_lookup_resolves_every_card_id(self):
        """Every index id resolves to itself first; no return exceeds 4,096 B."""
        if not (REPO / ssc.INDEX_PATH).is_file():
            self.skipTest("cards not generated")
        index = gc.load_card_index(REPO)
        contents = gc._card_contents(REPO, index)
        self.assertEqual(index["card_count"], len(index["cards"]))
        worst_json = worst_text = 0
        for entry in index["cards"]:
            payload = gc._enforce_budget(gc.lookup(REPO, entry["id"], index=index, contents=contents))
            self.assertEqual(payload["status"], gc.STATUS_OK, entry["id"])
            self.assertEqual(payload["cards"][0]["id"], entry["id"])
            worst_json = max(worst_json, gc.payload_bytes(payload))
            worst_text = max(worst_text, gc._stdout_text_bytes(gc.format_text(payload)))
        self.assertLessEqual(worst_json, gc.PAYLOAD_BYTES_LIMIT)
        self.assertLessEqual(worst_text, gc.MAX_STDOUT_BYTES)


class CliTests(unittest.TestCase):
    def _run(self, *argv, root=None):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        cmd = [sys.executable, str(INFRA / "governance_card.py"), *argv]
        if root:
            cmd += ["--root", str(root)]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env)

    def test_json_text_and_exit_codes(self):
        if not (REPO / ssc.INDEX_PATH).is_file():
            self.skipTest("cards not generated")
        js = self._run("M7.4-6", "--root", str(REPO))
        self.assertEqual(js.returncode, 0, js.stderr)
        payload = json.loads(js.stdout)
        self.assertEqual(payload["schema"], gc.CARD_SCHEMA)
        self.assertEqual(payload["cards"][0]["id"], "m7-4-6")
        self.assertLessEqual(len(js.stdout.encode("utf-8")), gc.MAX_STDOUT_BYTES + 2)
        text = self._run("M7.4-6", "--root", str(REPO), "--format", "text")
        self.assertEqual(text.returncode, 0)
        self.assertIn("m7-4-6", text.stdout)
        self.assertLessEqual(len(text.stdout.encode("utf-8")), gc.MAX_STDOUT_BYTES + 2)
        empty = self._run("   ", "--root", str(REPO))
        self.assertEqual(empty.returncode, 2)
        self.assertEqual(json.loads(empty.stdout)["status"], gc.STATUS_INVALID_QUERY)
        missing = self._run("M7.4", "--root", tempfile.mkdtemp(prefix="spg-card-none-"))
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(json.loads(missing.stdout)["status"], gc.STATUS_CARDS_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
