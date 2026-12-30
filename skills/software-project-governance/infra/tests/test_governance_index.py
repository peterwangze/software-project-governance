"""Unit tests for FEAT-144 D1 read-only governance index.

Covers corpus scope/parsing, schema and index_meta, FTS + CJK shadow and
fallbacks, freshness/staleness, incremental refresh, corruption/schema
rebuild, pending-rebuild marker and bounded replace retry, read busy timeout,
journal-mode whitelist and capability probing.  All fixtures are synthetic
temp trees; no real governance data or user paths are read.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -p "test_governance_index.py" -v
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import governance_index as gi  # noqa: E402
import index_corpus as ic  # noqa: E402
import index_lock as il  # noqa: E402

HAS_FTS5 = gi.probe_fts5()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _make_governance(root):
    """Create a synthetic .governance tree with all scope edge cases."""
    gov = os.path.join(root, ".governance")
    _write(os.path.join(gov, "plan-tracker.md"), (
        "# 项目管理工作流插件\n"
        "\n"
        "## 当前活跃事项\n"
        "\n"
        "说明文字不应被当作表行。\n"
        "\n"
        "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| P1 | FEAT-001 | 索引测试任务 Alpha | 测试 | 0.104.0 | 实现索引 | 进行中 |\n"
        "| **P2** | FIX-002 | 修复测试任务 Beta | 测试 | 0.104.0 | 修复缺陷 | 完成 |\n"
    ))
    _write(os.path.join(gov, "evidence-log.md"), (
        "# 当前项目证据记录\n"
        "\n"
        "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| EVD-001 | FEAT-001 | 实施 | 验证 | 治理索引测试正文 质量原则 ABC | loc-1 | dev | 2026-12-30 | G5 | refs[governance_id:DEC-001=resolvable] refs[evidence:EVD-000=resolvable] |\n"
        "\n"
        "段落行不是表行，不入索引。\n"
    ))
    _write(os.path.join(gov, "decision-log.md"), (
        "# 当前项目决策记录\n"
        "\n"
        "| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 | 影响范围 | 决策人 | 关联任务 | 后续动作 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| DEC-001 | 2026-12-20 | 决策主题中文内容 | 背景 | 决策内容 | 备选 | 原因 | 范围 | Coordinator | FEAT-001 | 无 |\n"
    ))
    _write(os.path.join(gov, "risk-log.md"), (
        "# 当前项目风险记录\n"
        "\n"
        "| 编号 | 日期 | 风险/阻塞描述 | 所属阶段 | 触发条件 | 影响 | 严重级别 | Owner | 当前状态 | 缓解动作 | 截止日期 | 关联任务 | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| RISK-001 | 2026-12-21 | 风险描述文本 | 测试 | 触发 | 影响 | 低 | Owner | 开放 | 缓解 | — | FEAT-001 | 无 |\n"
    ))
    _write(os.path.join(gov, "archive", "decisions", "v.md"), (
        "# 归档 Decision 记录 — v0.1.0\n"
        "\n"
        "## DEC-002: REL-113 归档决策标题文本 质量原则\n"
        "\n"
        "- 归档版本: v0.1.0\n"
        "\n"
        "> 原始决策记录（完整字段）：\n"
        "> | DEC-002 | 2026-12-01 | Coordinator | 引用行正文 归档 | 后续动作 |\n"
        "\n"
        "## DEC-004: REL-114 无引用行的标题记录\n"
    ))
    _write(os.path.join(gov, "archive", "evidence", "e.md"), (
        "# 归档 Evidence 记录 — v0.1.0\n"
        "\n"
        "| 证据ID | 关联Task | 摘要 | 日期 | 类型 | 产出 | 负责人 | 审查人 | 审查结果 | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| EVD-002 | FIX-002 | 归档证据摘要 | 2026-12-02 | 实施 | 产出 | dev | rev | PASS | refs[governance_id:DEC-002=resolvable] |\n"
    ))
    _write(os.path.join(gov, "archive", "index.md"),
           "# 归档索引\n| 编号 | 位置 |\n| --- | --- |\n| DEC-999 | 导航投影 |\n")
    _write(os.path.join(gov, "archive", ".migration", "old.md"),
           "# 迁移禁用\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| DEC-998 | x | y |\n")
    _write(os.path.join(gov, "materials", "FEAT-001", "note.md"),
           "# 材料\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| EVD-998 | x | y |\n")
    _write(os.path.join(gov, "review-FEAT-001-R0.md"),
           "# 审查回执\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| REVIEW-001 | x | y |\n")
    _write(os.path.join(gov, "notes.md"),
           "# 被审查事件引用的顶层笔记\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| NOTE-001 | x | y |\n")
    _write(os.path.join(gov, "review-workorder-demo.md"),
           "# 工单不是审查回执\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| DOC-777 | 工单行 | 说明 |\n")
    _write(os.path.join(gov, "project-principles.md"),
           "# 项目原则\n\n| 编号 | 原则 | 说明 | 版本 |\n| --- | --- | --- | --- |\n| P-001 | 事实原则 | 质量基线 | P-v8 |\n")
    _write(os.path.join(gov, "unit-table.md"), (
        "# 单元表\n"
        "\n"
        "| 编号 | 工作单元 | 内容 |\n"
        "| --- | --- | --- |\n"
        "| DEC-003 | DOC-030.inner | 单元行正文 质量原则 |\n"
    ))
    _write(os.path.join(gov, "authority-ledger", "events.jsonl"), (
        json.dumps({
            "kind": "review_recorded",
            "payload": {"report_path": ".governance/notes.md",
                        "review_id": "REVIEW-DEMO-R0"},
        }, ensure_ascii=False) + "\n"
        + json.dumps({
            "kind": "review_recorded",
            "payload": {"report_path": "docs/reviews/review-X-R0.md"},
        }, ensure_ascii=False) + "\n"
    ))
    return gov


def _build(gov, root, **kwargs):
    idx = kwargs.pop("index_path", os.path.join(root, "index.sqlite"))
    result = gi.build_index(gov, idx, budget_ms=kwargs.pop("budget_ms", 15000),
                            **kwargs)
    return result, idx


def _append_evidence_line(gov, row_id, summary, date="2026-12-31"):
    line = (
        "| %s | FEAT-001 | 实施 | 验证 | %s | loc-%s | dev | %s | G5 | |\n"
        % (row_id, summary, row_id, date))
    with open(os.path.join(gov, "evidence-log.md"), "a",
              encoding="utf-8", newline="\n") as handle:
        handle.write(line)


def _make_minimal_ledgers(root):
    """Four hot ledgers only; risk-log.md is the last file (highest rowids)."""
    gov = os.path.join(root, ".governance")
    _write(os.path.join(gov, "plan-tracker.md"), (
        "# 计划\n\n"
        "| 优先级 | ID | 事项 | 状态 |\n| --- | --- | --- | --- |\n"
        "| P1 | FEAT-001 | 基础任务 | 进行中 |\n"
    ))
    _write(os.path.join(gov, "evidence-log.md"), (
        "# 证据\n\n"
        "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 提交日期 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| EVD-001 | FEAT-001 | 实施 | 验证 | 基础证据正文 | 2026-12-30 |\n"
    ))
    _write(os.path.join(gov, "decision-log.md"), (
        "# 决策\n\n"
        "| 编号 | 日期 | 主题 | 关联任务 |\n| --- | --- | --- | --- |\n"
        "| DEC-001 | 2026-12-30 | 基础决策主题 | FEAT-001 |\n"
    ))
    _write(os.path.join(gov, "risk-log.md"), (
        "# 风险\n\n"
        "| 编号 | 日期 | 风险/阻塞描述 | 严重级别 | 关联任务 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| RISK-001 | 2026-12-30 | 旧词专属风险 | 低 | FEAT-001 |\n"
    ))
    return gov


def _clean_wal_copy(source_idx, dest_idx):
    """Create a clean WAL-header index with no non-empty WAL frames (test only)."""
    shutil.copyfile(source_idx, dest_idx)
    conn = sqlite3.connect(dest_idx)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    wal = dest_idx + "-wal"
    if os.path.exists(wal):
        if os.path.getsize(wal) > 0:
            raise AssertionError("clean WAL fixture unexpectedly has frames")
        os.remove(wal)
    shm = dest_idx + "-shm"
    if os.path.exists(shm):
        os.remove(shm)
    return dest_idx


def _dirty_wal_copy(source_idx, dest_idx):
    """Create crash-like residual main+nonempty -wal+-shm (test only)."""
    src = dest_idx + ".src"
    shutil.copyfile(source_idx, src)
    conn = sqlite3.connect(src)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute(
            "INSERT OR REPLACE INTO index_meta(key, value) "
            "VALUES('d1_wal_residual_test', '1')")
        conn.commit()
        if not os.path.isfile(src + "-wal") or os.path.getsize(src + "-wal") <= 0:
            raise AssertionError("dirty WAL fixture did not create frames")
        for suffix in ("", "-wal", "-shm"):
            candidate = src + suffix
            if os.path.exists(candidate):
                shutil.copyfile(candidate, dest_idx + suffix)
    finally:
        conn.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(src + suffix)
            except OSError:
                pass
    return dest_idx


def _row_by_id(rows, row_id, kind=None):
    for row in rows:
        if row.get("id") == row_id and (kind is None or row.get("kind") == kind):
            return row
    return None


class CorpusScopeAndParsingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-cic-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_corpus_files_scope_exclusions(self):
        files = ic.corpus_files(self.gov)
        expected_in = {
            "plan-tracker.md", "evidence-log.md", "decision-log.md",
            "risk-log.md", "archive/decisions/v.md",
            "archive/evidence/e.md", "project-principles.md",
            "unit-table.md", "review-workorder-demo.md",
        }
        for rel in expected_in:
            self.assertIn(rel, files, "missing in-scope file: %s" % rel)
        excluded = {
            "archive/index.md", "archive/.migration/old.md",
            "materials/FEAT-001/note.md", "review-FEAT-001-R0.md",
            "notes.md",
        }
        for rel in excluded:
            self.assertNotIn(rel, files, "excluded file leaked: %s" % rel)
        self.assertEqual(files[0], "plan-tracker.md")
        self.assertEqual(files[1], "evidence-log.md")

    def test_materials_never_walked_even_nested(self):
        deep = os.path.join(self.gov, "materials", "FEAT-001", "sub", "a.md")
        _write(deep, "| EVD-997 | x | y |\n")
        files = ic.corpus_files(self.gov)
        self.assertFalse(any("materials" in rel for rel in files))

    def test_parse_rows_kinds_fields_brief_and_hash(self):
        rows = ic.parse_corpus(self.gov)
        feat = _row_by_id(rows, "FEAT-001")
        self.assertIsNotNone(feat)
        self.assertEqual(feat["kind"], "row")
        self.assertEqual(feat["family"], "plan")
        self.assertEqual(feat["task_id"], "FEAT-001")
        self.assertIn("索引测试任务 Alpha", feat["brief"])
        self.assertEqual(feat["source_path"], "plan-tracker.md")
        self.assertEqual(feat["line_start"], feat["line_end"])
        with open(os.path.join(self.gov, "plan-tracker.md"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        raw_line = lines[feat["line_start"] - 1]
        self.assertEqual(feat["text"], raw_line)
        self.assertEqual(feat["row_sha256"],
                         ic.sha256_text(raw_line.replace("\r\n", "\n")))

        fix = _row_by_id(rows, "FIX-002")
        self.assertIsNotNone(fix, "bold **P2** priority second column id")
        self.assertEqual(fix["kind"], "row")

        evd = _row_by_id(rows, "EVD-001")
        self.assertEqual(evd["family"], "evidence")
        self.assertEqual(evd["task_id"], "FEAT-001")
        self.assertEqual(evd["date"], "2026-12-30")
        self.assertIn("治理索引测试正文", evd["brief"])
        self.assertLessEqual(len(evd["brief"]), 60)

        dec = _row_by_id(rows, "DEC-001")
        self.assertEqual(dec["family"], "decision")
        self.assertEqual(dec["date"], "2026-12-20")
        self.assertEqual(dec["task_id"], "FEAT-001")
        self.assertIn("决策主题中文内容", dec["brief"])

        risk = _row_by_id(rows, "RISK-001")
        self.assertEqual(risk["family"], "risk")
        self.assertEqual(risk["date"], "2026-12-21")
        self.assertEqual(risk["task_id"], "FEAT-001")
        self.assertIn("风险描述文本", risk["brief"])

        title = _row_by_id(rows, "DEC-002", "title")
        self.assertIsNotNone(title)
        self.assertEqual(title["family"], "archive-decisions")
        self.assertEqual(title["task_id"], "REL-113")
        self.assertIn("归档决策标题文本", title["brief"])
        self.assertLessEqual(len(title["brief"]), 60)

        ref = _row_by_id(rows, "DEC-002", "ref")
        self.assertIsNotNone(ref, "quoted archive row kept as kind=ref")
        self.assertIn("引用行正文", ref["text"])

        unit = _row_by_id(rows, "DEC-003")
        self.assertEqual(unit["unit_id"], "DOC-030.inner")

        # Table headers, separators, blanks and prose lines are skipped.
        self.assertIsNone(_row_by_id(rows, "DEC-999"))
        self.assertIsNone(_row_by_id(rows, "DEC-998"))
        self.assertIsNone(_row_by_id(rows, "EVD-998"))
        self.assertIsNone(_row_by_id(rows, "REVIEW-001"))
        self.assertIsNone(_row_by_id(rows, "NOTE-001"))
        self.assertIsNotNone(_row_by_id(rows, "DOC-777"))
        self.assertTrue(all(row["kind"] in ("title", "ref", "row")
                            for row in rows))
        self.assertFalse(any("优先级" in (row["text"] or "")
                             for row in rows), "header row must be skipped")
        self.assertFalse(any("---" in (row["text"] or "") and
                             (row["text"] or "").strip().startswith("|")
                             for row in rows), "separator row must be skipped")

    def test_relations_refs_and_dual_ref_edge(self):
        rows = ic.parse_corpus(self.gov)
        relations = ic.extract_relations(rows)
        self.assertIn(("EVD-001", "refs", "DEC-001"), relations)
        self.assertIn(("EVD-001", "refs", "EVD-000"), relations)
        self.assertIn(("EVD-002", "refs", "DEC-002"), relations)
        self.assertIn(("DEC-002", "ref", "DEC-002"), relations)
        self.assertNotIn(("DEC-004", "ref", "DEC-004"), relations)
        self.assertEqual(len(relations), len(set(relations)))

    def test_cjk_shadow_and_bigram_helpers(self):
        shadow = ic.cjk_shadow_text("治理记录 ABC 质量")
        self.assertEqual(shadow.split(),
                         ["治", "理", "记", "录",
                          ic.CJK_RUN_SEPARATOR, "质", "量"])
        self.assertEqual(ic.cjk_shadow_text("ABC only"), "")
        self.assertEqual(ic.cjk_bigrams("治理记录"), ["治理", "理记", "记录"])
        self.assertEqual(ic.cjk_bigrams("治理，记录"), ["治理", "记录"])

    def test_title_brief_deduplicates_adjacent_task_token(self):
        rows = ic.parse_corpus(self.gov)
        title = _row_by_id(rows, "DEC-002", "title")
        self.assertEqual(title["brief"].count("REL-113"), 1)
        self.assertNotIn("REL-113 REL-113", title["brief"])
        self.assertIn("归档决策标题文本", title["brief"])

    def test_normalize_ws_collapses_all_unicode_whitespace(self):
        samples = [
            "  a  b  ", "a\u3000b", "a\x0bb", "a\x0cb", "a\x1cb",
            "a\u00a0b", "a\u2028b", "a\u2029b", "a\u202fb", "a\u205fb",
        ]
        for sample in samples:
            self.assertEqual(
                ic.normalize_ws(sample), " ".join(sample.split()))
        self.assertEqual(ic.normalize_ws("a b c"), "a b c")

    def test_brief_deterministic_and_bounded(self):
        first = ic.parse_corpus(self.gov)
        second = ic.parse_corpus(self.gov)
        self.assertEqual([r["brief"] for r in first],
                         [r["brief"] for r in second])
        for row in first:
            self.assertLessEqual(len(row["brief"]), 60)
            self.assertNotIn("\n", row["brief"])

    def test_stat_sources_matches_scope(self):
        stats = ic.stat_sources(self.gov)
        files = ic.corpus_files(self.gov)
        self.assertEqual(sorted(stats.keys()), sorted(files))
        for rel, value in stats.items():
            self.assertEqual(len(value), 2)
            self.assertGreater(value[0], 0)
            self.assertGreater(value[1], 0)


class SchemaBuildMetaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-schema-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.result, self.idx = _build(self.gov, self.root)
        self.assertTrue(self.result.get("ok"), self.result)

    def tearDown(self):
        self.temp.cleanup()

    def test_build_result_and_index_meta(self):
        self.assertEqual(self.result["schema"], gi.BUILD_SCHEMA)
        self.assertEqual(self.result["status"], "built")
        self.assertEqual(self.result["reason"], "explicit_build")
        self.assertTrue(self.result["replaced"])
        conn = sqlite3.connect(self.idx)
        try:
            meta = gi._read_meta(conn)
            tables = gi._table_names(conn)
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        finally:
            conn.close()
        self.assertEqual(meta["schema_version"], str(gi.SCHEMA_VERSION))
        self.assertEqual(meta["sqlite_version"], sqlite3.sqlite_version)
        expected_mode = "wal" if il.wal_whitelisted() else "delete"
        self.assertEqual(meta["journal_mode"], expected_mode)
        self.assertEqual(journal, expected_mode)
        self.assertEqual(self.result["journal_mode"], expected_mode)
        self.assertTrue(meta.get("built_at"))
        self.assertEqual(meta["generator"], gi.SCRIPT_VERSION)
        self.assertEqual(meta["fts5"], "1" if HAS_FTS5 else "0")
        for name in ("records", "relations", "source_fingerprints",
                     "index_meta"):
            self.assertIn(name, tables)
        if HAS_FTS5:
            self.assertIn("records_fts", tables)
            self.assertIn("records_fts_cjk", tables)
        else:
            self.assertNotIn("records_fts", tables)
        self.assertGreaterEqual(int(meta["record_count"]), 10)
        self.assertGreaterEqual(int(meta["relation_count"]), 4)
        if expected_mode == "delete":
            self.assertFalse(os.path.exists(self.idx + "-wal"))

    def test_records_columns_text_and_rows(self):
        conn = sqlite3.connect(self.idx)
        try:
            columns = [row[1] for row in conn.execute(
                "PRAGMA table_info(records)").fetchall()]
            relation_cols = [row[1] for row in conn.execute(
                "PRAGMA table_info(relations)").fetchall()]
            fp_cols = [row[1] for row in conn.execute(
                "PRAGMA table_info(source_fingerprints)").fetchall()]
            text_row = conn.execute(
                "SELECT text, kind FROM records WHERE id='EVD-001' "
                "AND kind='row'").fetchone()
            ref_row = conn.execute(
                "SELECT kind, text FROM records WHERE id='DEC-002' "
                "AND kind='ref'").fetchone()
            fts_hit = None
            if HAS_FTS5:
                ref_rowid = conn.execute(
                    "SELECT rowid FROM records WHERE id='DEC-002' "
                    "AND kind='ref'").fetchone()[0]
                fts_hit = conn.execute(
                    "SELECT COUNT(*) FROM records_fts WHERE rowid=? "
                    "AND records_fts MATCH 'Coordinator'",
                    (ref_rowid,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(columns, list(gi.RECORD_COLUMNS))
        self.assertEqual(relation_cols,
                         ["src_id", "rel_type", "dst_id"])
        self.assertEqual(fp_cols,
                         ["path", "mtime_ns", "size", "sha256"])
        self.assertIsNotNone(text_row)
        self.assertIn("治理索引测试正文", text_row[0])
        self.assertIsNotNone(ref_row)
        self.assertEqual(ref_row[0], "ref")
        if HAS_FTS5:
            self.assertEqual(fts_hit, 0, "ref rows are not FTS hits")

    def test_source_fingerprints_cover_scope(self):
        conn = sqlite3.connect(self.idx)
        try:
            paths = sorted(row[0] for row in conn.execute(
                "SELECT path FROM source_fingerprints").fetchall())
        finally:
            conn.close()
        self.assertEqual(paths, sorted(ic.corpus_files(self.gov)))
        for rel in ("materials/FEAT-001/note.md", "archive/index.md"):
            self.assertNotIn(rel, paths)

    def test_exact_id_excludes_ref_row_and_title_wins(self):
        conn = sqlite3.connect(self.idx)
        try:
            rows = gi._exact_id_select(conn, "DEC-002", 5)
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "title")


class QueryFtsAndFallbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-query-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.result, self.idx = _build(self.gov, self.root)
        self.assertTrue(self.result.get("ok"), self.result)

    def tearDown(self):
        self.temp.cleanup()

    def test_query_exact_id_and_title_hit(self):
        result = gi.query_index(self.gov, "DEC-002", self.idx)
        self.assertEqual(result["status"], "fresh")
        self.assertEqual(result["mode"], "exact")
        self.assertEqual(result["count"], 1)
        hit = result["hits"][0]
        self.assertEqual(hit["id"], "DEC-002")
        self.assertEqual(hit["kind"], "title")
        self.assertEqual(hit["family"], "archive-decisions")
        self.assertIn("task_id", hit)
        self.assertIn("row_sha256", hit)
        self.assertIn("brief", hit)
        absent = gi.query_index(self.gov, "DEC-999", self.idx)
        self.assertEqual(absent["count"], 0)
        self.assertEqual(absent["mode"], "fallback")
        self.assertEqual(
            absent["fallback_reason"],
            "empty_fts" if HAS_FTS5 else "no_fts5")

    def test_id_phrase_expression_preserves_repeated_tokens(self):
        self.assertEqual(
            gi._u61_expression("FEAT-1-1", phrase=True), '"FEAT 1 1"')
        root2 = tempfile.mkdtemp(prefix="d1-phrase-", dir=self.root)
        gov2 = _make_minimal_ledgers(root2)
        _write(os.path.join(gov2, "plan-tracker.md"), (
            "# 计划\n\n"
            "| 优先级 | ID | 事项 | 状态 |\n| --- | --- | --- | --- |\n"
            "| P1 | FEAT-1 | 任务标题 | 进行中 |\n"))
        idx2 = os.path.join(root2, "phrase-index.sqlite")
        built = gi.build_index(gov2, idx2, budget_ms=15000)
        self.assertTrue(built.get("ok"), built)
        result = gi.query_index(gov2, "FEAT-1-1", idx2)
        self.assertEqual(result["status"], "fresh", result)
        self.assertEqual(result["count"], 0, result)
        self.assertEqual(result["mode"], "fallback", result)
        self.assertEqual(
            result["fallback_reason"],
            "empty_fts" if HAS_FTS5 else "no_fts5", result)
        self.assertNotIn("FEAT-1", [hit["id"] for hit in result["hits"]])
        sanity = gi.query_index(gov2, "FEAT-1", idx2)
        self.assertEqual(sanity["mode"], "exact", sanity)
        self.assertEqual(sanity["count"], 1, sanity)

    def test_id_shaped_non_record_words_use_search_fallback(self):
        root2 = tempfile.mkdtemp(prefix="d1-idword-", dir=self.root)
        gov2 = _make_governance(root2)
        _append_evidence_line(
            gov2, "EVD-009", "UTF-8 与 SHA-256 编码测试 治理索引")
        result, idx2 = _build(gov2, root2)
        self.assertTrue(result.get("ok"), result)
        for query_text in ("UTF-8", "SHA-256"):
            hit = gi.query_index(gov2, query_text, idx2)
            self.assertEqual(hit["status"], "fresh", hit)
            self.assertIn(hit["mode"], ("fts", "fallback"), hit)
            self.assertNotEqual(hit["mode"], "exact", hit)
            self.assertGreaterEqual(hit["count"], 1, hit)
            self.assertIn("EVD-009", [item["id"] for item in hit["hits"]])

    def test_query_chinese_and_english_fts(self):
        if HAS_FTS5:
            result = gi.query_index(self.gov, "治理索引测试正文", self.idx)
            self.assertEqual(result["status"], "fresh")
            self.assertEqual(result["mode"], "fts")
            self.assertIsNone(result["fallback_reason"])
            ids = [hit["id"] for hit in result["hits"]]
            self.assertIn("EVD-001", ids)
            quality = gi.query_index(self.gov, "质量原则", self.idx)
            self.assertIn(quality["mode"], ("fts", "exact"))
            self.assertTrue(quality["hits"])
            self.assertTrue(any(hit["id"] in
                                ("EVD-001", "DEC-002", "DEC-003")
                                for hit in quality["hits"]))
            english = gi.query_index(self.gov, "EVD-001", self.idx)
            self.assertEqual(english["mode"], "exact")
        else:
            result = gi.query_index(self.gov, "治理索引测试正文", self.idx)
            self.assertEqual(result["mode"], "fallback")
            self.assertEqual(result["fallback_reason"], "no_fts5")
            self.assertIn("EVD-001",
                          [hit["id"] for hit in result["hits"]])

    def test_short_query_and_empty_fts_fallback(self):
        short = gi.query_index(self.gov, "原", self.idx)
        self.assertEqual(short["status"], "fresh")
        self.assertEqual(short["mode"], "fallback")
        self.assertEqual(short["fallback_reason"], "short_query")
        self.assertTrue(short["hits"])
        absent = gi.query_index(self.gov, "甲乙丙丁戊己", self.idx, limit=10)
        self.assertEqual(absent["status"], "fresh")
        self.assertEqual(absent["mode"], "fallback")
        expected_reason = "empty_fts" if HAS_FTS5 else "no_fts5"
        self.assertEqual(absent["fallback_reason"], expected_reason)
        self.assertEqual(absent["count"], 0)

    def test_no_fts5_build_and_query_degradation(self):
        root2 = tempfile.mkdtemp(prefix="d1-nofts-", dir=self.root)
        gov2 = _make_governance(root2)
        result, idx2 = _build(
            gov2, root2, capabilities={"fts5": False})
        self.assertTrue(result.get("ok"), result)
        expected_mode = "wal" if il.wal_whitelisted() else "delete"
        self.assertEqual(result["journal_mode"], expected_mode)
        conn = sqlite3.connect(idx2)
        try:
            tables = gi._table_names(conn)
            meta = gi._read_meta(conn)
        finally:
            conn.close()
        self.assertNotIn("records_fts", tables)
        self.assertNotIn("records_fts_cjk", tables)
        self.assertEqual(meta["fts5"], "0")
        caps = {"fts5": False}
        exact = gi.query_index(gov2, "EVD-001", idx2, capabilities=caps)
        self.assertEqual(exact["mode"], "exact")
        self.assertIn("EVD-001", [h["id"] for h in exact["hits"]])
        literal = gi.query_index(gov2, "治理索引测试正文", idx2,
                                 capabilities=caps)
        self.assertEqual(literal["status"], "fresh")
        self.assertEqual(literal["mode"], "fallback")
        self.assertEqual(literal["fallback_reason"], "no_fts5")
        self.assertIn("EVD-001", [h["id"] for h in literal["hits"]])

    def test_probe_fts5_and_capabilities_shape(self):
        self.assertIsInstance(gi.probe_fts5(), bool)
        caps = gi.detect_capabilities()
        for key in ("sqlite_version", "platform", "fts5",
                    "wal_whitelisted", "schema"):
            self.assertIn(key, caps)
        self.assertEqual(caps["sqlite_version"], sqlite3.sqlite_version)
        with mock.patch.object(gi, "probe_fts5", return_value=False):
            self.assertFalse(gi.detect_capabilities()["fts5"])

    def test_read_path_zero_writes(self):
        def snapshot():
            result = {}
            for dirpath, _dirs, files in os.walk(self.gov):
                for name in files:
                    path = os.path.join(dirpath, name)
                    stat = os.stat(path)
                    result[os.path.relpath(path, self.gov)] = (
                        stat.st_mtime_ns, stat.st_size)
            return result

        before = snapshot()
        gi.query_index(self.gov, "治理索引测试正文", self.idx)
        gi.query_index(self.gov, "不存在的词组", self.idx)
        gi.status_index(self.gov, self.idx)
        after = snapshot()
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(self.idx + "-journal"))
        self.assertFalse(os.path.exists(self.idx + "-wal"))

    def test_busy_timeout_uses_min_budget_and_five_seconds(self):
        self.assertEqual(gi.read_busy_timeout_ms(3000), 3000)
        self.assertEqual(gi.read_busy_timeout_ms(8000), 5000)
        self.assertEqual(gi.read_busy_timeout_ms(120), 120)
        self.assertEqual(gi.read_busy_timeout_ms(-5), 0)
        result = gi.query_index(
            self.gov, "治理索引测试正文", self.idx, budget_ms=1200)
        self.assertLessEqual(result["busy_timeout_ms"], 5000)

    def test_read_wait_timeout_fallback_busy(self):
        expected_mode = "wal" if il.wal_whitelisted() else "delete"
        writer = sqlite3.connect(self.idx)
        try:
            writer.execute("PRAGMA busy_timeout=5000")
            writer.execute("BEGIN EXCLUSIVE")
            if expected_mode == "wal":
                result = gi.query_index(
                    self.gov, "治理索引测试正文", self.idx, budget_ms=300)
                self.assertEqual(result["status"], "fresh")
            else:
                started = time.monotonic()
                result = gi.query_index(
                    self.gov, "治理索引测试正文", self.idx, budget_ms=180)
                elapsed = (time.monotonic() - started) * 1000.0
                self.assertEqual(result["status"], "busy")
                self.assertEqual(result["mode"], "source_fallback")
                self.assertEqual(result["fallback_reason"], "busy")
                self.assertLessEqual(result["busy_timeout_ms"], 180)
                self.assertGreaterEqual(elapsed, 80)
                self.assertLess(elapsed, 1500)
                self.assertIn("EVD-001",
                              [h["id"] for h in result["hits"]])
        finally:
            writer.rollback()
            writer.close()
        fresh = gi.query_index(self.gov, "治理索引测试正文", self.idx)
        self.assertEqual(fresh["status"], "fresh")

    def test_source_fallback_skips_unreadable_file_with_payload_errors(self):
        os.remove(self.idx)
        real_parse = ic.parse_file

        def flaky_parse(root, rel, raw=None):
            if rel == "risk-log.md":
                raise PermissionError("archived while querying")
            return real_parse(root, rel, raw=raw)

        with mock.patch.object(ic, "parse_file", side_effect=flaky_parse):
            result = gi.query_index(
                self.gov, "治理索引测试正文", self.idx)
        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["mode"], "source_fallback")
        self.assertIn("EVD-001", [h["id"] for h in result["hits"]])
        self.assertTrue(result.get("source_errors"), result)
        self.assertEqual(
            [item["path"] for item in result["source_errors"]],
            ["risk-log.md"])
        self.assertIn("PermissionError", result["source_errors"][0]["error_detail"])

    def test_freshness_stale_falls_back_without_writing(self):
        index_stat = os.stat(self.idx)
        with open(os.path.join(self.gov, "evidence-log.md"), "a",
                  encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| EVD-003 | FEAT-001 | 实施 | 验证 | 新增过期检测行 治理索引 | "
                "loc-3 | dev | 2026-12-31 | G5 | |\n")
        result = gi.query_index(self.gov, "新增过期检测行", self.idx)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["mode"], "source_fallback")
        self.assertIn("EVD-003", [h["id"] for h in result["hits"]])
        after = os.stat(self.idx)
        self.assertEqual((index_stat.st_mtime_ns, index_stat.st_size),
                         (after.st_mtime_ns, after.st_size))
        status = gi.status_index(self.gov, self.idx)
        self.assertEqual(status["status"], "stale")
        self.assertIn("evidence-log.md",
                      status["freshness"]["changed"])

    def test_refresh_incremental_add_change_remove_and_relations(self):
        # Change evidence-log (new refs target), add a top-level file, remove risk-log.
        _write(os.path.join(self.gov, "evidence-log.md"), (
            "# 当前项目证据记录\n"
            "\n"
            "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| EVD-001 | FEAT-001 | 实施 | 验证 | 更新后的治理索引测试正文 | loc-1 | dev | 2026-12-30 | G5 | refs[governance_id:DEC-004=resolvable] |\n"
        ))
        _write(os.path.join(self.gov, "new-topic.md"), (
            "# 新主题\n| 编号 | 任务 | 内容 |\n| --- | --- | --- |\n"
            "| TOP-001 | FEAT-001 | 新增文件治理索引行 |\n"))
        os.remove(os.path.join(self.gov, "risk-log.md"))
        with mock.patch.object(ic, "parse_file",
                               wraps=ic.parse_file) as wrapped:
            refresh = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(refresh.get("ok"), refresh)
        self.assertEqual(refresh["status"], "refreshed")
        self.assertEqual(refresh["reason"], "incremental")
        self.assertEqual(refresh["changed_files"], ["evidence-log.md"])
        self.assertEqual(refresh["added_files"], ["new-topic.md"])
        self.assertEqual(refresh["removed_files"], ["risk-log.md"])
        # Only changed/added files were reparsed (not unchanged ones).
        parsed = sorted(call.args[1] for call in wrapped.call_args_list)
        self.assertEqual(parsed, ["evidence-log.md", "new-topic.md"])

        fresh = gi.query_index(self.gov, "更新后的治理索引测试正文", self.idx)
        self.assertEqual(fresh["status"], "fresh")
        self.assertIn("EVD-001", [h["id"] for h in fresh["hits"]])
        newq = gi.query_index(self.gov, "新增文件治理索引行", self.idx)
        self.assertIn("TOP-001", [h["id"] for h in newq["hits"]])
        gone = gi.query_index(self.gov, "RISK-001", self.idx)
        self.assertEqual(gone["count"], 0)
        conn = sqlite3.connect(self.idx)
        try:
            rels = conn.execute("SELECT src_id, rel_type, dst_id FROM relations "
                                "ORDER BY src_id, rel_type, dst_id").fetchall()
            count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        finally:
            conn.close()
        self.assertIn(("EVD-001", "refs", "DEC-004"), rels)
        self.assertNotIn(("EVD-001", "refs", "DEC-001"), rels)
        # archive/evidence/e.md is unchanged, so its relation survives:
        self.assertIn(("EVD-002", "refs", "DEC-002"), rels)
        self.assertGreater(count, 0)

    def test_refresh_without_changes_is_noop(self):
        before = os.stat(self.idx)
        result = gi.refresh_index(self.gov, self.idx, budget_ms=10000)
        after = os.stat(self.idx)
        self.assertTrue(result.get("ok"))
        self.assertEqual(result["status"], "fresh")
        self.assertEqual(result["reason"], "no_changes")
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)

    def test_refresh_missing_index_rebuilds(self):
        os.remove(self.idx)
        result = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["status"], "rebuilt")
        self.assertEqual(result["reason"], "missing")
        self.assertTrue(os.path.isfile(self.idx))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")

    def test_refresh_schema_mismatch_and_query_status(self):
        conn = sqlite3.connect(self.idx)
        try:
            conn.execute(
                "UPDATE index_meta SET value='999' WHERE key='schema_version'")
            conn.commit()
        finally:
            conn.close()
        status = gi.status_index(self.gov, self.idx)
        self.assertEqual(status["status"], "schema_mismatch")
        query = gi.query_index(self.gov, "治理索引测试正文", self.idx)
        self.assertEqual(query["status"], "schema_mismatch")
        self.assertEqual(query["mode"], "source_fallback")
        self.assertIn("EVD-001", [h["id"] for h in query["hits"]])
        refresh = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(refresh.get("ok"), refresh)
        self.assertEqual(refresh["status"], "rebuilt")
        self.assertEqual(refresh["reason"], "schema_mismatch")
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")

    def test_corruption_detection_and_auto_rebuild(self):
        # Truncate the index to half its bytes (malformed database image).
        size = os.path.getsize(self.idx)
        with open(self.idx, "r+b") as handle:
            handle.truncate(size // 2)
        status = gi.status_index(self.gov, self.idx)
        self.assertIn(status["status"], ("corrupt", "schema_mismatch"))
        query = gi.query_index(self.gov, "治理索引测试正文", self.idx)
        self.assertEqual(query["status"], "corrupt")
        self.assertEqual(query["mode"], "source_fallback")
        self.assertIn("EVD-001", [h["id"] for h in query["hits"]])
        refresh = gi.refresh_index(self.gov, self.idx, budget_ms=20000)
        self.assertTrue(refresh.get("ok"), refresh)
        self.assertEqual(refresh["status"], "rebuilt")
        self.assertIn(refresh["reason"], ("corrupt", "schema_mismatch"))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")
        good = gi.query_index(self.gov, "治理索引测试正文", self.idx)
        self.assertIn("EVD-001", [h["id"] for h in good["hits"]])

    def test_quick_check_failure_detection(self):
        # Flip bytes inside a b-tree page while keeping the SQLite header.
        conn = sqlite3.connect(self.idx)
        try:
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        finally:
            conn.close()
        with open(self.idx, "r+b") as handle:
            handle.seek(page_size * 2)
            payload = handle.read(min(256, page_size))
            handle.seek(page_size * 2)
            handle.write(bytes(byte ^ 0xFF for byte in payload))
        conn = sqlite3.connect(self.idx)
        try:
            checks = gi._quick_check(conn)
        except sqlite3.DatabaseError as exc:
            checks = ["error:" + str(exc)]
        finally:
            conn.close()
        self.assertNotEqual(checks, ["ok"],
                            "page flip did not trip quick_check")
        refresh = gi.refresh_index(self.gov, self.idx, budget_ms=20000)
        self.assertTrue(refresh.get("ok"), refresh)
        self.assertIn(refresh["reason"], ("corrupt", "schema_mismatch"))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")


class PendingMarkerAndLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-marker-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")

    def tearDown(self):
        self.temp.cleanup()

    def test_replace_with_retry_increasing_delays_and_deadline(self):
        sleeps = []
        attempts = {"n": 0}

        def failing_replace(_source, _target):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise PermissionError("locked")
            return None

        deadline = time.monotonic() + 2.0
        ok, count, error = il.replace_with_retry(
            "s", "t", deadline, replace_func=failing_replace,
            sleep_func=sleeps.append)
        self.assertTrue(ok)
        self.assertEqual(count, 3)
        self.assertIsNone(error)
        self.assertEqual(len(sleeps), 2)
        self.assertLess(sleeps[0], sleeps[1])

        deadline = time.monotonic() + 0.15
        attempts["n"] = 0
        sleeps2 = []
        ok, count, error = il.replace_with_retry(
            "s", "t", deadline,
            replace_func=lambda s, t: (_ for _ in ()).throw(
                PermissionError("stuck")),
            sleep_func=sleeps2.append)
        self.assertFalse(ok)
        self.assertIsInstance(error, PermissionError)
        self.assertGreaterEqual(count, 2)
        self.assertLessEqual(len(sleeps2), count)

    def test_pending_marker_written_on_replace_failure_and_cleared_on_rebuild(self):
        _build(self.gov, self.root, index_path=self.idx)
        with mock.patch.object(
                il, "replace_with_retry",
                return_value=(False, 3, PermissionError("target locked"))):
            failed = gi.build_index(
                self.gov, self.idx, budget_ms=2000)
        self.assertFalse(failed.get("ok"))
        self.assertEqual(failed["status"], "pending_rebuild")
        self.assertEqual(failed["reason"], "replace_failed")
        marker = il.read_pending_marker(self.gov)
        self.assertIsNotNone(marker)
        self.assertEqual(marker["reason"], "replace_failed")
        self.assertTrue(os.path.isfile(il.pending_marker_path(self.gov)))
        status = gi.status_index(self.gov, self.idx)
        self.assertEqual(status["status"], "pending_rebuild")
        self.assertTrue(status["pending_rebuild"])
        query = gi.query_index(self.gov, "治理索引测试正文", self.idx)
        self.assertEqual(query["status"], "pending_rebuild")
        self.assertEqual(query["mode"], "source_fallback")
        self.assertIn("EVD-001", [h["id"] for h in query["hits"]])
        # The next explicit rebuild retries and clears the marker.
        rebuilt = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(rebuilt.get("ok"), rebuilt)
        self.assertEqual(rebuilt["status"], "rebuilt")
        self.assertEqual(rebuilt["reason"], "pending_rebuild")
        self.assertIsNone(il.read_pending_marker(self.gov))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")

    def test_successful_build_clears_existing_marker(self):
        _build(self.gov, self.root, index_path=self.idx)
        il.write_pending_marker(self.gov, {"reason": "manual"})
        self.assertIsNotNone(il.read_pending_marker(self.gov))
        result = gi.build_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(result.get("ok"), result)
        self.assertIsNone(il.read_pending_marker(self.gov))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")

    def test_marker_clear_failure_returns_pending_rebuild(self):
        _build(self.gov, self.root, index_path=self.idx)
        il.write_pending_marker(self.gov, {"reason": "manual"})
        marker_path = il.pending_marker_path(self.gov)
        real_unlink = os.unlink

        def failing_unlink(path):
            if os.path.abspath(str(path)) == os.path.abspath(marker_path):
                raise PermissionError("marker busy")
            return real_unlink(path)

        with mock.patch("os.unlink", side_effect=failing_unlink):
            result = gi.build_index(self.gov, self.idx, budget_ms=2000)
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result["status"], "pending_rebuild")
        self.assertEqual(result["reason"], "marker_clear_failed")
        self.assertTrue(os.path.isfile(marker_path))
        marker = il.read_pending_marker(self.gov)
        self.assertEqual(marker.get("reason"), "marker_clear_failed")
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "pending_rebuild")
        rebuilt = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(rebuilt.get("ok"), rebuilt)
        self.assertEqual(rebuilt["reason"], "pending_rebuild")
        self.assertIsNone(il.read_pending_marker(self.gov))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")

    def test_build_lock_timeout_reports_busy(self):
        # Simulate a held lock by acquiring it in-process (same OS lock family).
        lockfile = il.lock_path(self.gov)
        held = il.cross_process_lock(lockfile, timeout_s=2.0)
        with held:
            result = gi.build_index(self.gov, self.idx, budget_ms=120)
        self.assertFalse(result.get("ok"))
        self.assertEqual(result["status"], "busy")
        self.assertEqual(result["reason"], "lock_timeout")
        self.assertFalse(os.path.isfile(self.idx))

    def test_lock_oserror_and_temp_io_error_are_structured(self):
        with mock.patch.object(
                il, "cross_process_lock",
                side_effect=PermissionError("lock dir denied")):
            built = gi.build_index(self.gov, self.idx, budget_ms=500)
            refreshed = gi.refresh_index(self.gov, self.idx, budget_ms=500)
        for result in (built, refreshed):
            self.assertFalse(result.get("ok"), result)
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["reason"], "lock_error")
            self.assertIn("PermissionError", result.get("error_detail", ""))
        blocker = os.path.join(self.root, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        bad_idx = os.path.join(blocker, "index.sqlite")
        bad = gi.build_index(self.gov, bad_idx, budget_ms=1000)
        self.assertFalse(bad.get("ok"), bad)
        self.assertEqual(bad["status"], "error")
        self.assertEqual(bad["reason"], "io_error")
        self.assertIn("error_detail", bad)

    def test_lock_file_reused_and_timeout_configurable(self):
        lockfile = il.lock_path(self.gov)
        with il.cross_process_lock(lockfile, timeout_s=1.0):
            self.assertTrue(os.path.isfile(lockfile))
        self.assertTrue(os.path.isfile(lockfile))
        with self.assertRaises(il.LockTimeoutError):
            with il.cross_process_lock(lockfile, timeout_s=0.05):
                with il.cross_process_lock(lockfile, timeout_s=0.05):
                    pass


class SourceReadRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-source-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")
        built = gi.build_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(built.get("ok"), built)

    def tearDown(self):
        self.temp.cleanup()

    def test_parse_corpus_skips_oserror_and_reports(self):
        real_parse = ic.parse_file

        def raising_parse(root, rel, raw=None):
            if rel == "risk-log.md":
                raise FileNotFoundError("moved to archive")
            return real_parse(root, rel, raw=raw)

        errors = []
        with mock.patch.object(ic, "parse_file", side_effect=raising_parse):
            rows = ic.parse_corpus(
                self.gov, ["risk-log.md", "evidence-log.md"], errors=errors)
        self.assertIn("EVD-001", [row["id"] for row in rows])
        self.assertEqual([item["path"] for item in errors],
                         ["risk-log.md"])
        self.assertIn("FileNotFoundError", errors[0]["error_detail"])

    def test_refresh_retries_file_appended_during_read(self):
        ledger = os.path.join(self.gov, "evidence-log.md")
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| EVD-RACE-1 | FEAT-001 | 实施 | 验证 | 并发追加第一行 | "
                "loc-r1 | dev | 2026-12-31 | G5 | |\n")
        state = {"calls": 0, "appended": 0}
        real_fstat = os.fstat

        def flaky_fstat(fd):
            state["calls"] += 1
            if state["calls"] == 2 and not state["appended"]:
                with open(ledger, "a", encoding="utf-8",
                          newline="\n") as handle:
                    handle.write(
                        "| EVD-RACE-2 | FEAT-001 | 实施 | 验证 | "
                        "并发追加第二行 | loc-r2 | dev | 2026-12-31 | G5 | |\n")
                state["appended"] += 1
            return real_fstat(fd)

        with mock.patch.object(gi.os, "fstat", side_effect=flaky_fstat):
            result = gi.refresh_index(self.gov, self.idx, budget_ms=15000)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(state["appended"], 1)
        self.assertEqual(result["status"], "refreshed")
        conn = sqlite3.connect(self.idx)
        try:
            stored = conn.execute(
                "SELECT mtime_ns, size FROM source_fingerprints "
                "WHERE path='evidence-log.md'").fetchone()
            ids = [row[0] for row in conn.execute(
                "SELECT id FROM records WHERE source_path='evidence-log.md' "
                "AND kind != 'ref'").fetchall()]
        finally:
            conn.close()
        stat = os.stat(ledger)
        self.assertEqual(stored, (stat.st_mtime_ns, stat.st_size))
        self.assertIn("EVD-RACE-1", ids)
        self.assertIn("EVD-RACE-2", ids)
        fresh = gi.query_index(self.gov, "并发追加第二行", self.idx)
        self.assertEqual(fresh["status"], "fresh")
        self.assertIn("EVD-RACE-2", [hit["id"] for hit in fresh["hits"]])

    def test_persistent_churn_returns_source_unstable_and_stays_stale(self):
        ledger = os.path.join(self.gov, "evidence-log.md")
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| EVD-CHURN-0 | FEAT-001 | 实施 | 验证 | 初始变化行 | "
                "loc-c0 | dev | 2026-12-31 | G5 | |\n")
        state = {"calls": 0}
        real_fstat = os.fstat

        def churning_fstat(fd):
            state["calls"] += 1
            with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(
                    "| EVD-CHURN-%d | FEAT-001 | 实施 | 验证 | 漂移行 %d | "
                    "loc-c%d | dev | 2026-12-31 | G5 | |\n"
                    % (state["calls"], state["calls"], state["calls"]))
            return real_fstat(fd)

        with mock.patch.object(gi.os, "fstat", side_effect=churning_fstat):
            result = gi.refresh_index(self.gov, self.idx, budget_ms=2000)
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["reason"], "source_unstable")
        self.assertTrue(result.get("source_stale"))
        self.assertGreaterEqual(state["calls"], 2)
        status = gi.status_index(self.gov, self.idx)
        self.assertEqual(status["status"], "stale")


class WalReadPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-walread-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.base_idx = os.path.join(self.root, "base.sqlite")
        built = gi.build_index(self.gov, self.base_idx, budget_ms=15000)
        self.assertTrue(built.get("ok"), built)

    def tearDown(self):
        self.temp.cleanup()

    def _snapshot(self, paths):
        result = {}
        for path in paths:
            if os.path.exists(path):
                stat = os.stat(path)
                with open(path, "rb") as handle:
                    digest = ic.sha256_bytes(handle.read())
                result[os.path.basename(path)] = (
                    stat.st_mtime_ns, stat.st_size, digest)
        return result

    def test_clean_wal_read_uses_immutable_and_zero_writes(self):
        idx = _clean_wal_copy(
            self.base_idx, os.path.join(self.root, "clean-wal.sqlite"))
        self.assertTrue(gi._db_uses_wal(idx))
        paths = [idx]
        before = self._snapshot(paths)
        dir_before = sorted(os.listdir(self.root))
        query = gi.query_index(self.gov, "治理索引测试正文", idx)
        self.assertEqual(query["status"], "fresh", query)
        self.assertGreater(query["count"], 0)
        status = gi.status_index(self.gov, idx)
        self.assertEqual(status["status"], "fresh", status)
        self.assertEqual(before, self._snapshot(paths))
        self.assertEqual(dir_before, sorted(os.listdir(self.root)))

    def test_dirty_wal_read_falls_back_without_touching_sidecars(self):
        idx = _dirty_wal_copy(
            self.base_idx, os.path.join(self.root, "dirty-wal.sqlite"))
        self.assertTrue(gi._db_uses_wal(idx))
        self.assertGreater(os.path.getsize(idx + "-wal"), 0)
        self.assertTrue(os.path.exists(idx + "-shm"))
        paths = [idx, idx + "-wal", idx + "-shm"]
        before = self._snapshot(paths)
        dir_before = sorted(os.listdir(self.root))
        query = gi.query_index(self.gov, "治理索引测试正文", idx)
        self.assertEqual(query["status"], "wal_uncheckpointed", query)
        self.assertEqual(query["mode"], "source_fallback")
        self.assertEqual(query["fallback_reason"], "wal_uncheckpointed")
        self.assertIn("EVD-001", [hit["id"] for hit in query["hits"]])
        self.assertIn("source_errors", query)
        status = gi.status_index(self.gov, idx)
        self.assertEqual(status["status"], "wal_uncheckpointed", status)
        self.assertTrue(status.get("read_fallback"))
        self.assertEqual(before, self._snapshot(paths))
        self.assertEqual(dir_before, sorted(os.listdir(self.root)))

    def test_rebuild_recovers_wal_residual_without_unsafe_unlink(self):
        idx = _dirty_wal_copy(
            self.base_idx, os.path.join(self.root, "residual-wal.sqlite"))
        self.assertGreater(os.path.getsize(idx + "-wal"), 0)
        result = gi.build_index(self.gov, idx, budget_ms=15000)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["status"], "built")
        self.assertEqual(gi.status_index(self.gov, idx)["status"], "fresh")
        query = gi.query_index(self.gov, "治理索引测试正文", idx)
        self.assertEqual(query["status"], "fresh", query)
        self.assertGreater(query["count"], 0)
        stale_wal = idx + "-wal"
        if os.path.exists(stale_wal):
            self.assertEqual(os.path.getsize(stale_wal), 0)

    def test_readonly_open_unavailable_falls_back_without_writes(self):
        idx = _clean_wal_copy(
            self.base_idx, os.path.join(self.root, "ro-fail.sqlite"))
        paths = [idx]
        before = self._snapshot(paths)
        real_connect = sqlite3.connect

        def failing_connect(target, *args, **kwargs):
            if isinstance(target, str) and "immutable=1" in target:
                raise sqlite3.OperationalError("unable to open database file")
            return real_connect(target, *args, **kwargs)

        with mock.patch.object(gi.sqlite3, "connect",
                               side_effect=failing_connect):
            query = gi.query_index(self.gov, "治理索引测试正文", idx)
            status = gi.status_index(self.gov, idx)
        self.assertEqual(query["status"], "readonly_unavailable", query)
        self.assertEqual(query["mode"], "source_fallback")
        self.assertIn("EVD-001", [hit["id"] for hit in query["hits"]])
        self.assertEqual(status["status"], "readonly_unavailable", status)
        self.assertEqual(before, self._snapshot(paths))


@unittest.skipUnless(HAS_FTS5, "requires SQLite FTS5 for cross-capability tests")
class CrossCapabilityRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-caps-")
        self.root = self.temp.name

    def tearDown(self):
        self.temp.cleanup()

    def _db_state(self, idx):
        conn = sqlite3.connect(idx)
        try:
            tables = gi._table_names(conn)
            meta = gi._read_meta(conn)
        finally:
            conn.close()
        return tables, meta

    def _risk_rowid(self, idx, row_id):
        conn = sqlite3.connect(idx)
        try:
            row = conn.execute(
                "SELECT rowid FROM records WHERE id=? AND kind != 'ref'",
                (row_id,)).fetchone()
        finally:
            conn.close()
        return row[0] if row else None

    def _replace_risk_ledger(self, gov):
        _write(os.path.join(gov, "risk-log.md"), (
            "# 风险\n\n"
            "| 编号 | 日期 | 风险/阻塞描述 | 严重级别 | 关联任务 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| RISK-099 | 2026-12-31 | 全新文本内容 | 低 | FEAT-001 |\n"
        ))

    def test_capability_1_to_0_then_back_rebuilds_fts(self):
        gov = _make_minimal_ledgers(self.root)
        idx = os.path.join(self.root, "index.sqlite")
        built = gi.build_index(
            gov, idx, capabilities={"fts5": True}, budget_ms=15000)
        self.assertTrue(built.get("ok"), built)
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "1")
        self.assertTrue(set(gi.FTS_TABLES).issubset(tables))
        # No file changes but runtime capability differs: must rebuild, not
        # report fresh/no_changes with meta.fts5=1.
        empty_refresh = gi.refresh_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(empty_refresh.get("ok"), empty_refresh)
        self.assertEqual(empty_refresh["status"], "rebuilt")
        self.assertEqual(empty_refresh["reason"], "capability_mismatch")
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "0")
        self.assertFalse(set(gi.FTS_TABLES).intersection(tables))
        # Replace the highest-rowid file under 0-FTS -> rowid is reused.
        old_risk_rowid = self._risk_rowid(idx, "RISK-001")
        self._replace_risk_ledger(gov)
        r1 = gi.refresh_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(r1.get("ok"), r1)
        self.assertEqual(r1["status"], "refreshed")
        self.assertEqual(self._risk_rowid(idx, "RISK-099"), old_risk_rowid)
        # Add a new row, still under 0-FTS.
        _append_evidence_line(gov, "EVD-099", "治理新增独特词组")
        r2 = gi.refresh_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(r2["status"], "refreshed")
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "0")
        self.assertFalse(set(gi.FTS_TABLES).intersection(tables))
        literal = gi.query_index(
            gov, "治理新增独特词组", idx, capabilities={"fts5": False})
        self.assertEqual(literal["status"], "fresh", literal)
        self.assertEqual(literal["mode"], "fallback")
        self.assertEqual(literal["fallback_reason"], "no_fts5")
        self.assertIn("EVD-099", [h["id"] for h in literal["hits"]])
        literal_new = gi.query_index(
            gov, "全新文本内容", idx, capabilities={"fts5": False})
        self.assertEqual(literal_new["status"], "fresh", literal_new)
        self.assertIn("RISK-099", [h["id"] for h in literal_new["hits"]])
        # A runtime FTS5 host must see the capability_mismatch degradation
        # until the refresh rebuilds with the current capability.
        mismatch = gi.query_index(
            gov, "全新文本内容", idx, capabilities={"fts5": True})
        self.assertEqual(mismatch["status"], "capability_mismatch", mismatch)
        self.assertEqual(mismatch["mode"], "source_fallback")
        r3 = gi.refresh_index(
            gov, idx, capabilities={"fts5": True}, budget_ms=15000)
        self.assertTrue(r3.get("ok"), r3)
        self.assertEqual(r3["status"], "rebuilt")
        self.assertEqual(r3["reason"], "capability_mismatch")
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "1")
        self.assertTrue(set(gi.FTS_TABLES).issubset(tables))
        q_new = gi.query_index(
            gov, "治理新增独特词组", idx, capabilities={"fts5": True})
        self.assertEqual(q_new["status"], "fresh", q_new)
        self.assertEqual(q_new["mode"], "fts", q_new)
        self.assertIn("EVD-099", [h["id"] for h in q_new["hits"]])
        q_risk = gi.query_index(
            gov, "全新文本内容", idx, capabilities={"fts5": True})
        self.assertEqual(q_risk["status"], "fresh", q_risk)
        self.assertEqual(q_risk["mode"], "fts", q_risk)
        self.assertIn("RISK-099", [h["id"] for h in q_risk["hits"]])
        q_old = gi.query_index(
            gov, "旧词专属风险", idx, capabilities={"fts5": True})
        self.assertEqual(q_old["status"], "fresh", q_old)
        self.assertEqual(q_old["count"], 0, q_old)
        self.assertNotIn("RISK-099", [h["id"] for h in q_old["hits"]])

    def test_capability_0_to_1_rebuilds_fts_after_rowid_reuse(self):
        gov = _make_minimal_ledgers(self.root)
        idx = os.path.join(self.root, "index.sqlite")
        built = gi.build_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(built.get("ok"), built)
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "0")
        self.assertFalse(set(gi.FTS_TABLES).intersection(tables))
        old_risk_rowid = self._risk_rowid(idx, "RISK-001")
        self._replace_risk_ledger(gov)
        r1 = gi.refresh_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(r1.get("ok"), r1)
        self.assertEqual(r1["status"], "refreshed")
        self.assertEqual(self._risk_rowid(idx, "RISK-099"), old_risk_rowid)
        _append_evidence_line(gov, "EVD-099", "治理新增独特词组")
        r2 = gi.refresh_index(
            gov, idx, capabilities={"fts5": False}, budget_ms=15000)
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(r2["status"], "refreshed")
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "0")
        self.assertFalse(set(gi.FTS_TABLES).intersection(tables))
        lit_a = gi.query_index(
            gov, "治理新增独特词组", idx, capabilities={"fts5": False})
        self.assertIn("EVD-099", [h["id"] for h in lit_a["hits"]])
        lit_b = gi.query_index(
            gov, "全新文本内容", idx, capabilities={"fts5": False})
        self.assertIn("RISK-099", [h["id"] for h in lit_b["hits"]])
        r3 = gi.refresh_index(
            gov, idx, capabilities={"fts5": True}, budget_ms=15000)
        self.assertTrue(r3.get("ok"), r3)
        self.assertEqual(r3["status"], "rebuilt")
        self.assertEqual(r3["reason"], "capability_mismatch")
        tables, meta = self._db_state(idx)
        self.assertEqual(meta["fts5"], "1")
        self.assertTrue(set(gi.FTS_TABLES).issubset(tables))
        q_a = gi.query_index(
            gov, "治理新增独特词组", idx, capabilities={"fts5": True})
        self.assertEqual(q_a["status"], "fresh", q_a)
        self.assertEqual(q_a["mode"], "fts", q_a)
        self.assertIn("EVD-099", [h["id"] for h in q_a["hits"]])
        q_b = gi.query_index(
            gov, "全新文本内容", idx, capabilities={"fts5": True})
        self.assertEqual(q_b["status"], "fresh", q_b)
        self.assertEqual(q_b["mode"], "fts", q_b)
        self.assertIn("RISK-099", [h["id"] for h in q_b["hits"]])
        q_old = gi.query_index(
            gov, "旧词专属风险", idx, capabilities={"fts5": True})
        self.assertEqual(q_old["status"], "fresh", q_old)
        self.assertEqual(q_old["count"], 0, q_old)
        self.assertNotIn("RISK-099", [h["id"] for h in q_old["hits"]])


class RealLedgerLayoutTests(unittest.TestCase):
    def test_real_ledger_layouts_map_headers_and_brief(self):
        temp = tempfile.TemporaryDirectory(prefix="d1-layout-")
        try:
            root = temp.name
            gov = os.path.join(root, ".governance")
            _write(os.path.join(gov, "decision-log.md"), (
                "# 当前项目决策记录\n\n"
                "本文件记录关键决策。\n\n"
                "| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 | 影响范围 | 决策人 | 关联任务 | 后续动作 |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "\n"
                "HISTORICAL_TAG_AUTHORIZATION_JSON: {\"decision_id\": \"DEC-999\"}\n"
                "\n"
                "| DEC-002 | 2026-04-17 | 适配优先级 | 当前需要先服务主流 coding agent | 优先支持 Claude 和 Codex，Gemini 先预留兼容层 | 备选 | 原因 | 范围 | Coordinator | DESIGN-001 | 后续动作 |\n"
                "\n"
                "| DEC-003 | 2026-04-18 | 另一主题 | 背景 | 不应选中的决策内容 | 备选 | 原因 | 范围 | Coordinator | DESIGN-002 | 后续 |\n"
            ))
            _write(os.path.join(gov, "evidence-log.md"), (
                "# 当前项目证据记录\n\n"
                "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "| EVD-707 | AUDIT-133, RISK-037 | 审计 | Loop Engineering 0.66.0 实现后实证审计与独立三角色结论 | 事实依据：(1) 6 个专项模块 99/99 PASS，0 FAIL | docs/audit.md | Coordinator | 2026-07-11 | G11 | 审计完成，修复待执行 |\n"
                "\n"
                "| QA-FEAT-001-R0 | FEAT-001 | QA | **PASS：** 实际运行记录内容非常长的一段证据正文 | 短备注 | QA | 2026-07-12 | G11 | FAIL |\n"
                "\n"
                "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "| EVD-100 | FEAT-001 | 实施 | 验证 | 首句摘要。第二句不应入 brief 事实依据：隐藏内容 | loc-1 | dev | 2026-12-30 | G5 | 通过 |\n"
            ))
            _write(os.path.join(gov, "risk-log.md"), (
                "# 当前项目风险记录\n\n"
                "| 编号 | 日期 | 风险/阻塞描述 | 所属阶段 | 触发条件 | 影响 | 严重级别 | Owner | 当前状态 | 缓解动作 | 截止日期 | 关联任务 | 备注 |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "\n"
                "## 条件触发的风险\n\n"
                "以下条目继续保留风险状态。\n\n"
                "| RISK-059 | 2026-09-25 | 前置硬门 · 决策账切换到 JSON 权威 | 存储切换 | 提出切换授权 | 归档写错权威面 | 高 | 存储维护者 | 已缓解 | 保留前置条件 | — | FEAT-061 | 来源 |\n"
            ))
            rows = ic.parse_corpus(gov)
            dec = _row_by_id(rows, "DEC-002")
            self.assertIsNotNone(dec)
            self.assertEqual(dec["date"], "2026-04-17")
            self.assertEqual(dec["task_id"], "DESIGN-001")
            self.assertIn("适配优先级", dec["brief"])
            self.assertNotIn("优先支持 Claude", dec["brief"])
            self.assertTrue(dec["brief"].startswith("DEC-002 "))
            evd = _row_by_id(rows, "EVD-707")
            self.assertIsNotNone(evd)
            self.assertEqual(evd["date"], "2026-07-11")
            self.assertTrue(evd["brief"].startswith("EVD-707 "))
            self.assertNotIn("事实依据", evd["brief"])
            self.assertTrue(evd["brief"].startswith("EVD-707 "))
            evd100 = _row_by_id(rows, "EVD-100")
            self.assertIsNotNone(evd100)
            self.assertIn("首句摘要", evd100["brief"])
            self.assertNotIn("第二句", evd100["brief"])
            self.assertNotIn("事实依据", evd100["brief"])
            self.assertNotIn("隐藏内容", evd100["brief"])
            qa = _row_by_id(rows, "QA-FEAT-001-R0")
            self.assertIsNotNone(qa)
            self.assertIn("PASS", qa["brief"])
            self.assertNotIn("短备注", qa["brief"])
            risk = _row_by_id(rows, "RISK-059")
            self.assertIsNotNone(risk)
            self.assertEqual(risk["date"], "2026-09-25")
            self.assertEqual(risk["task_id"], "FEAT-061")
            self.assertIn("前置硬门", risk["brief"])
            self.assertNotIn("提出切换授权", risk["brief"])
            for row in rows:
                self.assertLessEqual(len(row["brief"]), 60)
        finally:
            temp.cleanup()


class WalWhitelistAndJournalModeTests(unittest.TestCase):
    def test_wal_whitelist_matrix(self):
        self.assertFalse(any(
            entry[0].lower().startswith("win") for entry in il.WAL_WHITELIST))
        self.assertTrue(il.wal_whitelisted("3.51.3", "linux"))
        self.assertTrue(il.wal_whitelisted("3.51.4", "linux"))
        self.assertTrue(il.wal_whitelisted("3.52.0", "linux"))
        self.assertFalse(il.wal_whitelisted("3.51.2", "linux"))
        self.assertFalse(il.wal_whitelisted("3.50.4", "linux"))
        self.assertFalse(il.wal_whitelisted("3.51.3", "win32"))
        self.assertFalse(il.wal_whitelisted("3.51.3", "darwin"))
        self.assertEqual(il.parse_version("3.51.3"), (3, 51, 3))
        self.assertGreaterEqual(il.parse_version("3.51.3"),
                                il.parse_version("3.51.3"))

    def test_journal_mode_fallback_when_wal_fails(self):
        class _Cursor:
            def __init__(self, value):
                self.value = value

            def fetchone(self):
                return (self.value,)

        class _FakeConn:
            def __init__(self, wal_raises=True, wal_value="delete"):
                self.calls = []
                self.wal_raises = wal_raises
                self.wal_value = wal_value

            def execute(self, sql):
                self.calls.append(sql)
                if sql == "PRAGMA journal_mode=WAL":
                    if self.wal_raises:
                        raise sqlite3.OperationalError("wal unavailable")
                    return _Cursor(self.wal_value)
                if sql == "PRAGMA journal_mode=DELETE":
                    return _Cursor("delete")
                if sql == "PRAGMA journal_mode":
                    return _Cursor("delete")
                raise AssertionError(sql)

        failing = _FakeConn(wal_raises=True)
        self.assertEqual(gi._set_journal_mode(failing, True), "delete")
        self.assertIn("PRAGMA journal_mode=WAL", failing.calls)
        self.assertIn("PRAGMA journal_mode=DELETE", failing.calls)

        not_wal = _FakeConn(wal_raises=False, wal_value="delete")
        self.assertEqual(gi._set_journal_mode(not_wal, True), "delete")
        self.assertIn("PRAGMA journal_mode=DELETE", not_wal.calls)

        default = _FakeConn(wal_raises=True)
        self.assertEqual(gi._set_journal_mode(default, False), "delete")
        self.assertNotIn("PRAGMA journal_mode=WAL", default.calls)

    def test_build_default_mode_matches_whitelist(self):
        temp = tempfile.TemporaryDirectory(prefix="d1-journal-")
        try:
            gov = _make_governance(temp.name)
            result, idx = _build(gov, temp.name)
            self.assertTrue(result.get("ok"), result)
            expected = "wal" if il.wal_whitelisted() else "delete"
            self.assertEqual(result["journal_mode"], expected)
            conn = sqlite3.connect(idx)
            try:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
            finally:
                conn.close()
            self.assertEqual(mode, expected)
            if expected == "wal":
                # Explicitly assert the whitelisted WAL path from CI 3.51.3.
                self.assertEqual(mode, "wal")
            else:
                self.assertEqual(mode, "delete")
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
