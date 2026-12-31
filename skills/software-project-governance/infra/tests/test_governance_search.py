"""FEAT-145 (0.104.0 D2) governance-search tests.

Covers the read-only search entry: JSON schema/hit fields, ID/literal/rewrite
ranking via D1 + wrapper supplementary fusion, relation trace (fresh index SQL
and source fallback), canonical ref-row promotion, governance_missing/invalid
query, zero writes, stale/corrupt/pending fallback, explicit --refresh status
whitelist, 4096 B JSON/text budget (CRLF worst case), limit clamping, CLI
end-to-end and Python 3.9 compatibility.

All fixtures are temporary trees; no dependency on local D0 materials.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import governance_index as gi  # noqa: E402
import governance_search as gs  # noqa: E402
import index_corpus as ic  # noqa: E402
import index_lock as il  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _tree_snapshot(root):
    state = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            stat = path.stat()
            state[rel] = (
                stat.st_size, stat.st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest())
    return state


PLAN = """# D2 检索夹具

## 项目配置

- **项目名称**: D2 检索夹具
- **项目目标**: 索引检索与关系追溯

## 优先级一览

| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| P1 | FEAT-121 | 普通工单瘦身与资源试用 | TRIAGE | 0.104.0 | 验收 | 进行中 |
| P1 | FIX-504 | 续办单笔事务夹具 | TRIAGE | 0.104.0 | 验收 | 进行中 |
| P2 | FEAT-200 | 归档证据任务 | TRIAGE | 0.104.0 | 验收 | 进行中 |
"""

EVIDENCE = """# 当前项目证据记录

| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EVD-2254 | FEAT-121 | 影响分析 | 目标对齐 | 普通工单瘦身与资源试用正文，含 refs[governance_id:DEC-396=resolvable] | skills/software-project-governance/infra/TOOLS.md | dev | 2026-11-19 | G11 | 定向验收通过 |
| REVIEW-FEAT-121-R0 | FEAT-121 | 治理记录 | review-record | review 结论记录（round 0） | review-FEAT-121-R0.md | Code Reviewer | 2026-11-19 | G11 | APPROVED |
| FIX-Entry | FIX-504 | 实施 | 证据类型 | 通用检索行甲 | loc | dev | 2026-12-20 | G5 | 备注 |
"""

DECISION = """# 当前项目决策记录

| 编号 | 日期 | 主题 | 背景 | 决策内容 | 决策人 | 关联任务 |
| --- | --- | --- | --- | --- | --- | --- |
| DEC-100 | 2026-12-20 | 发布回执校验 | 旧发布回执 | 0.103.2 提交后旧发布回执会不会误报 的夹具正文 | Coordinator | REL-113 |
"""

DECISION_ARCHIVE = """# 决策归档

## DEC-396: 常规事务工单交给执行者

归档版本 v0.100.0

> 原始决策记录（完整字段）：

> | DEC-396 | 2026-11-19 | Coordinator | 常规事务工单交给执行者，协调者持锁与签收留在原协议。派发工单不再重复取锁。 | 正文证据 0.103.2 提交后必然误报 |
"""

DECISION_ARCHIVE_571 = """# 决策归档 0.103.4

## DEC-571: REL-113 B7 收尾短标题

- 归档版本: v0.103.4

> 原始决策记录（完整字段）：

> | DEC-571 | 2026-12-13 | Coordinator | REL-113 B7 收尾：0.103.2 提交后旧发布回执必然误报，需退掉 recheck 标记。 | 正文补充 |
"""

EVIDENCE_ARCHIVE = """# 证据归档 v0.99.0

| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EVD-3001 | FEAT-200 | 归档阶段 | 验证 | 归档证据正文 refs[governance_id:DEC-396=resolvable] | archive.md | dev | 2026-10-01 | G5 | 归档 |
"""

RISK = """# 当前项目风险记录

| 编号 | 日期 | 风险/阻塞描述 | 所属阶段 | 严重级别 | 关联任务 |
| --- | --- | --- | --- | --- | --- |
| RISK-001 | 2026-12-20 | 检索索引风险描述 | 实施 | 低 | FEAT-121 |
"""


def _make_governance(root, *, many_rows=0):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    _write(gov / "plan-tracker.md", PLAN)
    _write(gov / "evidence-log.md", EVIDENCE)
    _write(gov / "decision-log.md", DECISION)
    _write(gov / "risk-log.md", RISK)
    _write(gov / "archive" / "decisions" / "decisions-v0.1.0-0.100.0.md",
           DECISION_ARCHIVE)
    _write(gov / "archive" / "decisions" / "decisions-v0.1.0-0.103.4.md",
           DECISION_ARCHIVE_571)
    _write(gov / "archive" / "evidence" / "evidence-v0.1.0-0.99.0.md",
           EVIDENCE_ARCHIVE)
    _write(gov / "materials" / "DOC-030" / "private.md",
           "# 私有材料\n\n材料私有词 不可检索\n")
    _write(gov / "review-FEAT-121-R0.md",
           "# 审查报告原件\n\n审查报告私有词 不可检索\n")
    if many_rows:
        extra = [
            "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for index in range(many_rows):
            extra.append(
                "| EVD-%04d | FEAT-121 | 阶段 | 类型 | 公共检索词 长摘要%s | "
                "loc | dev | 2026-12-20 | G5 | 备注 |"
                % (5000 + index, "甲乙丙丁戊己庚辛" * 6))
        long_name = "evidence-" + ("x" * 100) + ".md"
        _write(gov / "archive" / "evidence" / long_name,
               "# 归档证据\n\n" + "\n".join(extra) + "\n")
    return gov


def _run_cli(argv, cwd):
    completed = subprocess.run(
        [sys.executable, "-I", str(CLI)] + [str(arg) for arg in argv],
        cwd=str(cwd), capture_output=True, timeout=180, check=False)
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    return completed.returncode, stdout, stderr, completed.stdout


def _find_hit(payload, target_id):
    return [hit for hit in payload.get("hits") or [] if hit.get("id") == target_id]


class SearchPayloadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "project"
        self.gov = _make_governance(self.root)
        self.index = self.tmp / "scratch.sqlite"
        result = gi.build_index(str(self.gov), str(self.index), budget_ms=20000)
        self.assertTrue(result["ok"], result.get("reason"))

    def test_schema_hit_fields_and_no_absolute_paths(self):
        payload = gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(self.index), budget_ms=3000)
        self.assertEqual(payload["schema"], "governance-search/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertEqual(payload["index"]["mode"], "exact")
        self.assertFalse(payload["index"]["degraded"])
        self.assertIsNone(payload["index"]["fallback_reason"])
        self.assertIsNone(payload["trace"])
        self.assertEqual(payload["count"], len(payload["hits"]))
        self.assertTrue(payload["hits"])
        hit = payload["hits"][0]
        self.assertEqual(
            set(hit),
            {"id", "kind", "family", "task", "date", "path", "line",
             "row_sha256", "brief", "drift"})
        self.assertEqual(hit["id"], "EVD-2254")
        self.assertEqual(hit["path"], "evidence-log.md")
        self.assertIsNone(hit["drift"])
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn(str(self.gov), serialized)
        self.assertNotIn(str(self.index), serialized)
        self.assertNotIn("index_path", serialized)
        self.assertNotIn("governance_root", serialized)
        self.assertNotIn('"error"', serialized)

    def test_id_literal_and_absent_queries(self):
        exact = gs.build_search_payload(
            str(self.gov), "FIX-504", index_path=str(self.index))
        self.assertEqual(exact["hits"][0]["id"], "FIX-504")
        self.assertEqual(exact["index"]["mode"], "exact")
        literal = gs.build_search_payload(
            str(self.gov), "发布回执校验", index_path=str(self.index))
        self.assertEqual(literal["index"]["status"], "fresh")
        self.assertIn("DEC-100", [hit["id"] for hit in literal["hits"]])
        absent = gs.build_search_payload(
            str(self.gov), "FIX-987654321", index_path=str(self.index))
        self.assertEqual(absent["hits"], [])
        self.assertEqual(absent["count"], 0)

    def test_materials_and_review_reports_excluded_but_review_row_searchable(self):
        materials = gs.build_search_payload(
            str(self.gov), "材料私有词", index_path=str(self.index))
        self.assertEqual(materials["hits"], [])
        review_file = gs.build_search_payload(
            str(self.gov), "审查报告私有词", index_path=str(self.index))
        self.assertEqual(review_file["hits"], [])
        review_row = gs.build_search_payload(
            str(self.gov), "REVIEW-FEAT-121-R0", index_path=str(self.index))
        self.assertTrue(review_row["hits"])
        self.assertEqual(review_row["hits"][0]["id"], "REVIEW-FEAT-121-R0")
        self.assertEqual(review_row["hits"][0]["path"], "evidence-log.md")

    def test_busy_fallback_uses_source_trace(self):
        import sqlite3
        with mock.patch.object(
                gi, "_connect_readonly",
                side_effect=sqlite3.OperationalError("database is locked")):
            payload = gs.build_search_payload(
                str(self.gov), "FEAT-121", index_path=str(self.index))
        self.assertEqual(payload["index"]["status"], "busy")
        self.assertEqual(payload["index"]["mode"], "source_fallback")
        self.assertTrue(payload["index"]["degraded"])
        self.assertEqual(payload["index"]["fallback_reason"], "busy")
        self.assertEqual(
            [row["id"] for row in payload["trace"]["path"]],
            ["EVD-2254", "DEC-396"])

    def test_enrichment_errors_degrade_structurally(self):
        fake_row = {"id": "X-1", "kind": "row", "family": "evidence",
                    "task_id": "FEAT-121", "date": "2026-12-20",
                    "source_path": "evidence-log.md", "line_start": 1,
                    "row_sha256": "a" * 64, "brief": "x", "text": "x"}
        with mock.patch.object(
                gs, "_read_index_data", side_effect=RuntimeError("read fail")), \
             mock.patch.object(
                gs, "_trace_from_rows", side_effect=RuntimeError("trace fail")), \
             mock.patch.object(
                gs, "supplementary_hits", return_value=[fake_row]), \
             mock.patch.object(
                gs, "fuse_hits", side_effect=RuntimeError("fuse fail")):
            payload = gs.build_search_payload(
                str(self.gov), "普通工单", index_path=str(self.index))
        self.assertEqual(payload["status"], "ok")
        self.assertIsNone(payload["trace"])
        self.assertIn("EVD-2254", [hit["id"] for hit in payload["hits"]])
        self.assertLessEqual(gs.payload_bytes(payload), gs.PAYLOAD_BYTES_LIMIT)

    def test_trace_from_fresh_index_sql(self):
        payload = gs.build_search_payload(
            str(self.gov), "FEAT-121", index_path=str(self.index))
        self.assertEqual(payload["hits"][0]["id"], "FEAT-121")
        trace = payload["trace"]
        self.assertIsNotNone(trace)
        self.assertEqual(trace["mode"], "relations")
        self.assertEqual(trace["seed"], "EVD-2254")
        self.assertEqual(
            [row["id"] for row in trace["path"]], ["EVD-2254", "DEC-396"])
        self.assertEqual(trace["path"][0]["family"], "evidence")
        self.assertEqual(trace["path"][1]["kind"], "title")
        self.assertEqual(trace["path"][1]["family"], "archive-decisions")
        self.assertEqual(trace["path"][1]["path"],
                         "archive/decisions/decisions-v0.1.0-0.100.0.md")

    def test_trace_archive_evidence_task_match(self):
        payload = gs.build_search_payload(
            str(self.gov), "FEAT-200", index_path=str(self.index))
        trace = payload["trace"]
        self.assertIsNotNone(trace)
        self.assertEqual(
            [row["id"] for row in trace["path"]], ["EVD-3001", "DEC-396"])
        self.assertEqual(trace["path"][0]["family"], "archive-evidence")

    def test_trace_source_fallback_when_stale(self):
        evidence = self.gov / "evidence-log.md"
        evidence.write_text(
            evidence.read_text(encoding="utf-8") + "| EVD-2999 | FEAT-121 | 备注 |",
            encoding="utf-8")
        payload = gs.build_search_payload(
            str(self.gov), "FEAT-121", index_path=str(self.index))
        self.assertEqual(payload["index"]["status"], "stale")
        self.assertEqual(payload["index"]["mode"], "source_fallback")
        self.assertTrue(payload["index"]["degraded"])
        self.assertEqual(payload["index"]["fallback_reason"], "stale")
        trace = payload["trace"]
        self.assertIsNotNone(trace)
        self.assertEqual(
            [row["id"] for row in trace["path"]], ["EVD-2254", "DEC-396"])

    def test_trace_source_fallback_when_corrupt_and_pending(self):
        self.index.write_bytes(b"not a sqlite database at all")
        payload = gs.build_search_payload(
            str(self.gov), "FEAT-121", index_path=str(self.index))
        self.assertEqual(payload["index"]["status"], "corrupt")
        self.assertEqual(payload["index"]["mode"], "source_fallback")
        self.assertTrue(payload["index"]["degraded"])
        self.assertEqual(
            [row["id"] for row in payload["trace"]["path"]],
            ["EVD-2254", "DEC-396"])

        # Rebuild a healthy index, then a pending-rebuild marker degrades read.
        rebuilt = gi.build_index(str(self.gov), str(self.index), budget_ms=20000)
        self.assertTrue(rebuilt["ok"], rebuilt.get("reason"))
        il.write_pending_marker(str(self.gov), {"reason": "replace_failed"})
        try:
            pending = gs.build_search_payload(
                str(self.gov), "FEAT-121", index_path=str(self.index))
            self.assertEqual(pending["index"]["status"], "pending_rebuild")
            self.assertEqual(pending["index"]["mode"], "source_fallback")
            self.assertEqual(
                [row["id"] for row in pending["trace"]["path"]],
                ["EVD-2254", "DEC-396"])
        finally:
            il.clear_pending_marker(str(self.gov))

    def test_supplementary_ref_promotion_keeps_canonical_hit(self):
        payload = gs.build_search_payload(
            str(self.gov), "0.103.2 提交后旧发布回执会不会误报？",
            index_path=str(self.index), limit=5)
        hits = _find_hit(payload, "DEC-571")
        self.assertTrue(hits, payload["hits"])
        hit = hits[0]
        self.assertEqual(hit["kind"], "title")
        self.assertEqual(hit["path"], "archive/decisions/decisions-v0.1.0-0.103.4.md")
        self.assertNotIn("ref", [row.get("kind") for row in payload["hits"]])
        self.assertEqual(payload["index"]["status"], "fresh")

    def test_exact_id_queries_are_not_reordered_by_supplementary(self):
        payload = gs.build_search_payload(
            str(self.gov), "DEC-396", index_path=str(self.index))
        self.assertEqual(payload["index"]["mode"], "exact")
        self.assertEqual(payload["hits"][0]["id"], "DEC-396")
        self.assertNotIn("DEC-571", [hit["id"] for hit in payload["hits"]])

    def test_limit_clamping(self):
        for value, expected in ((None, 5), (-1, 5), (0, 5), (1, 1),
                                (5, 5), (10, 10), (99, 10), ("x", 5)):
            self.assertEqual(gs.normalize_limit(value), expected, value)
        payload = gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(self.index), limit=99)
        self.assertEqual(payload["limit"], 10)
        payload = gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(self.index), limit=0)
        self.assertEqual(payload["limit"], 5)


class MissingAndValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.empty = self.tmp / "empty project"
        self.empty.mkdir()

    def test_governance_missing_structured_status(self):
        payload = gs.build_search_payload(
            str(self.empty / ".governance"), "EVD-2254")
        self.assertEqual(payload["status"], "governance_missing")
        self.assertEqual(payload["index"]["status"], "governance_missing")
        self.assertEqual(payload["hits"], [])
        self.assertIn("维护工作区", payload["remedy"])
        self.assertEqual(payload["trace"], None)
        self.assertNotIn(str(self.empty), json.dumps(payload, ensure_ascii=False))

    def test_invalid_query_and_budget_paths(self):
        payload = gs.build_search_payload("", "   ")
        self.assertEqual(payload["status"], "invalid_query")
        self.assertEqual(payload["index"]["status"], "not_queried")
        self.assertEqual(payload["hits"], [])
        self.assertLessEqual(gs.payload_bytes(payload), gs.PAYLOAD_BYTES_LIMIT)
        long_query = "长查询" * 3000
        payload = gs.build_search_payload(str(self.empty / ".governance"), long_query)
        self.assertEqual(payload["status"], "governance_missing")
        self.assertLessEqual(gs.payload_bytes(payload), gs.PAYLOAD_BYTES_LIMIT)
        self.assertTrue(payload.get("query_truncated"))

    def test_zero_writes_by_default(self):
        self.root = self.tmp / "zero-write project"
        gov = _make_governance(self.root)
        before = _tree_snapshot(self.root)
        payload = gs.build_search_payload(str(gov), "EVD-2254", budget_ms=3000)
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertEqual(payload["index"]["mode"], "source_fallback")
        self.assertTrue(payload["index"]["degraded"])
        self.assertIn("EVD-2254", [hit["id"] for hit in payload["hits"]])
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)
        self.assertFalse((gov / ".index.sqlite").exists())
        self.assertFalse((gov / ".index.lock").exists())

    def test_zero_writes_with_external_index(self):
        self.root = self.tmp / "external-index project"
        gov = _make_governance(self.root)
        index = self.tmp / "external.sqlite"
        built = gi.build_index(str(gov), str(index), budget_ms=20000)
        self.assertTrue(built["ok"], built.get("reason"))
        before = _tree_snapshot(self.root)
        payload = gs.build_search_payload(
            str(gov), "FEAT-121", index_path=str(index))
        self.assertEqual(payload["index"]["status"], "fresh")
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "refresh project"
        self.gov = _make_governance(self.root)
        self.index = self.tmp / "refresh.sqlite"

    def test_refresh_builds_and_queries(self):
        payload = gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(self.index),
            refresh=True, budget_ms=20000)
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertEqual(payload["status"], "ok")
        refresh = payload["index"]["refresh"]
        self.assertTrue(refresh["attempted"])
        self.assertTrue(refresh["ok"])
        self.assertIn(refresh["status"], ("rebuilt", "built"))
        self.assertNotIn("index_path", refresh)
        self.assertNotIn("governance_root", refresh)
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn(str(self.index), serialized)

    def test_refresh_incremental_and_failure_whitelist(self):
        gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(self.index),
            refresh=True, budget_ms=20000)
        evidence = self.gov / "evidence-log.md"
        evidence.write_text(
            evidence.read_text(encoding="utf-8")
            + "| EVD-7777 | FEAT-121 | 阶段 | 类型 | 重生词检索唯一正文 | loc | dev | 2026-12-21 | G5 | 备注 |\n",
            encoding="utf-8")
        payload = gs.build_search_payload(
            str(self.gov), "重生词", index_path=str(self.index),
            refresh=True, budget_ms=20000)
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertTrue(payload["index"]["refresh"]["ok"])
        self.assertEqual(payload["index"]["refresh"]["status"], "refreshed")
        self.assertEqual(payload["index"]["refresh"]["changed"], 1)
        self.assertIn("EVD-7777", [hit["id"] for hit in payload["hits"]])

        absolute = "C:\\Users\\alice\\project\\.governance\\.index.sqlite"
        fake = {
            "ok": False, "status": "busy", "reason": "lock_timeout",
            "index_path": absolute, "governance_root": "C:\\Users\\alice\\project",
            "error_detail": absolute, "added": 0, "changed": 0, "removed": 0,
        }
        with mock.patch.object(gi, "refresh_index", return_value=fake):
            failed = gs.build_search_payload(
                str(self.gov), "EVD-2254", index_path=str(self.index),
                refresh=True, budget_ms=3000)
        self.assertFalse(failed["index"]["refresh"]["ok"])
        self.assertEqual(failed["index"]["refresh"]["status"], "busy")
        self.assertEqual(failed["index"]["refresh"]["reason"], "lock_timeout")
        self.assertNotIn("index_path", failed["index"]["refresh"])
        self.assertNotIn("governance_root", failed["index"]["refresh"])
        serialized = json.dumps(failed, ensure_ascii=False)
        self.assertNotIn("C:\\\\Users", serialized)
        self.assertNotIn("alice", serialized)
        # Query still ran after refresh failure.
        self.assertEqual(failed["status"], "ok")
        self.assertIn("EVD-2254", [hit["id"] for hit in failed["hits"]])


class BudgetAndTextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "budget project"
        self.gov = _make_governance(self.root, many_rows=12)
        self.index = self.tmp / "budget.sqlite"
        result = gi.build_index(str(self.gov), str(self.index), budget_ms=20000)
        self.assertTrue(result["ok"], result.get("reason"))

    def test_many_hits_json_and_text_budget(self):
        payload = gs.build_search_payload(
            str(self.gov), "公共检索词", index_path=str(self.index),
            limit=10, budget_ms=3000)
        self.assertEqual(payload["status"], "ok")
        self.assertLessEqual(gs.payload_bytes(payload), gs.PAYLOAD_BYTES_LIMIT)
        self.assertTrue(payload["truncated"])
        self.assertGreater(payload["omitted"], 0)
        self.assertLessEqual(len(payload["hits"]), 10)
        self.assertGreaterEqual(len(payload["hits"]), 1)
        text = gs.format_text(payload)
        self.assertLessEqual(gs._stdout_text_bytes(text), gs.MAX_STDOUT_BYTES)
        self.assertIn("Governance Search governance-search/1", text)
        self.assertNotIn(str(self.root), text)

    def test_enforce_budget_trims_hits_before_trace_and_keeps_seed(self):
        payload = gs._base_payload(
            "长查询", "ok",
            gs._index_block("fresh", "fts", None, False),
            [{"id": "EVD-%d" % i, "kind": "row", "family": "evidence",
              "task": "FEAT-1", "date": "2026-12-20", "path": "evidence-log.md",
              "line": i, "row_sha256": "a" * 64, "brief": "摘要" * 40,
              "drift": None} for i in (1, 2)],
            {"mode": "relations", "seed": "EVD-0",
             "path": [{"id": "EVD-%d" % i, "kind": "title",
                       "family": "archive-decisions", "task": None,
                       "date": None,
                       "path": "archive/decisions/" + ("x" * 300) + ".md",
                       "line": i, "row_sha256": "b" * 64,
                       "brief": "很长的追溯摘要" * 20, "drift": None}
                      for i in range(12)]},
            5, 3000, time.monotonic(), time.monotonic)
        payload["query"] = "长" * 400
        result = gs._enforce_budget(payload)
        self.assertLessEqual(gs.payload_bytes(result), gs.PAYLOAD_BYTES_LIMIT)
        # Design order: hits are trimmed (keeping the first) before trace.path.
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["hits"]), 1)
        self.assertTrue(result["trace_truncated"])
        self.assertLess(len(result["trace"]["path"]), 12)
        self.assertGreaterEqual(len(result["trace"]["path"]), 1)
        self.assertEqual(result["trace"]["path"][0]["id"], "EVD-0")
        self.assertGreaterEqual(result["trace_omitted"], 1)
        self.assertTrue(result.get("query_truncated"))

    def test_long_query_cli_stdout_bytes(self):
        unrelated = self.tmp / "cwd"
        unrelated.mkdir()
        long_query = "超长查询词" * 1500
        code, stdout, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", long_query,
             "--index", str(self.index), "--format", "json"], unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        payload = json.loads(stdout)
        self.assertEqual(payload["schema"], "governance-search/1")
        self.assertLessEqual(gs.payload_bytes(payload), gs.PAYLOAD_BYTES_LIMIT)
        self.assertTrue(payload.get("query_truncated"))

    def test_text_cli_stdout_bytes(self):
        unrelated = self.tmp / "cwd-text"
        unrelated.mkdir()
        code, stdout, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "公共检索词",
             "--index", str(self.index), "--limit", "10", "--format", "text"],
            unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        self.assertTrue(stdout.startswith(
            "Governance Search governance-search/1 | query:"))
        self.assertNotIn(str(self.root), stdout)

    def test_trace_cap_disclosed(self):
        # Add enough destination decisions to exceed TRACE_MAX_ROWS.
        gov = self.gov
        archive = gov / "archive" / "decisions" / "decisions-v0.1.0-0.100.0.md"
        lines = [archive.read_text(encoding="utf-8")]
        extra = []
        for index in range(8):
            extra.append(
                "## DEC-%03d: 追溯目标 %d\n\n> | DEC-%03d | 2026-11-19 | Coordinator | 正文 %d |\n"
                % (400 + index, index, 400 + index, index))
        archive.write_text("\n".join(lines + extra), encoding="utf-8")
        # Reference all eight decisions from the hot evidence row.
        evidence = gov / "evidence-log.md"
        text = evidence.read_text(encoding="utf-8")
        refs = "; ".join(
            "refs[governance_id:DEC-%03d=resolvable]" % (400 + index)
            for index in range(8))
        text = text.replace("[governance_id:DEC-396=resolvable]",
                            refs + "; refs[governance_id:DEC-396=resolvable]")
        evidence.write_text(text, encoding="utf-8")
        refreshed = gs.build_search_payload(
            str(gov), "FEAT-121", index_path=str(self.index),
            refresh=True, budget_ms=20000)
        trace = refreshed["trace"]
        self.assertIsNotNone(trace)
        self.assertLessEqual(len(trace["path"]), gs.TRACE_MAX_ROWS)
        self.assertTrue(refreshed.get("trace_truncated"))
        self.assertGreaterEqual(refreshed.get("trace_omitted", 0), 1)


def seed_id(payload):
    return payload["trace"]["path"][0]["id"]


class CliEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "cli project"
        self.gov = _make_governance(self.root)
        self.index = self.tmp / "cli.sqlite"
        result = gi.build_index(str(self.gov), str(self.index), budget_ms=20000)
        self.assertTrue(result["ok"], result.get("reason"))
        self.unrelated = self.tmp / "unrelated"
        self.unrelated.mkdir()

    def test_cli_json_and_text_from_unrelated_cwd(self):
        code, stdout, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "FEAT-121",
             "--index", str(self.index), "--format", "json"], self.unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        payload = json.loads(stdout)
        self.assertEqual(payload["schema"], "governance-search/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["hits"][0]["id"], "FEAT-121")
        self.assertEqual([row["id"] for row in payload["trace"]["path"]],
                         ["EVD-2254", "DEC-396"])
        self.assertNotIn(str(self.root), stdout)

        code, text_out, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "EVD-2254",
             "--index", str(self.index), "--format", "text"], self.unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        self.assertIn("Governance Search governance-search/1", text_out)
        self.assertIn("EVD-2254", text_out)

    def test_cli_governance_dir_override_and_validation(self):
        other_root = self.tmp / "other project"
        other_gov = _make_governance(other_root)
        # The other gov has the same fixture; use a distinct row to prove override.
        evidence = other_gov / "evidence-log.md"
        evidence.write_text(
            evidence.read_text(encoding="utf-8").replace(
                "普通工单瘦身与资源试用正文", "覆盖目标正文"),
            encoding="utf-8")
        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(self.root), "governance-search",
             "覆盖目标正文", "--governance-dir", str(other_gov),
             "--format", "json"], self.unrelated)
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertIn("EVD-2254", [hit["id"] for hit in payload["hits"]])

        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "   ",
             "--format", "json"], self.unrelated)
        self.assertEqual(code, 2, stderr)
        self.assertEqual(json.loads(stdout)["status"], "invalid_query")

        empty = self.tmp / "empty cli"
        empty.mkdir()
        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(empty), "governance-search", "EVD-2254",
             "--format", "json"], self.unrelated)
        self.assertEqual(code, 0, stderr)
        missing = json.loads(stdout)
        self.assertEqual(missing["status"], "governance_missing")
        self.assertIn("维护工作区", missing["remedy"])

    def test_cli_refresh_explicit_write_and_no_abs_paths(self):
        scratch_index = self.tmp / "refresh-cli.sqlite"
        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "EVD-2254",
             "--index", str(scratch_index), "--refresh", "--format", "json",
             "--budget-ms", "20000"], self.unrelated)
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertTrue(payload["index"]["refresh"]["attempted"])
        self.assertTrue(payload["index"]["refresh"]["ok"])
        self.assertNotIn("index_path", payload["index"]["refresh"])
        self.assertNotIn(str(self.root), stdout)
        self.assertNotIn(str(scratch_index), stdout)

    def test_host_root_unavailable_exit_1_structured(self):
        args = SimpleNamespace(
            query="EVD-2254", limit=5, format="json", governance_dir=None,
            index=None, budget_ms=3000, refresh=False, project_root=None)
        output = io.StringIO()
        with mock.patch("resolve_entry.resolve_host_root", return_value=None):
            with contextlib.redirect_stdout(output):
                with self.assertRaises(SystemExit) as caught:
                    gs.cmd_governance_search(args)
        self.assertEqual(caught.exception.code, 1)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["schema"], "governance-search/1")
        self.assertEqual(payload["status"], "host_root_unavailable")
        self.assertEqual(payload["index"]["status"], "not_queried")
        self.assertIn("project-root", payload["remedy"])
        self.assertLessEqual(
            len(output.getvalue().encode("utf-8")) + 2, gs.MAX_STDOUT_BYTES)


class Python39AndImportTests(unittest.TestCase):
    def test_module_is_python39_compatible_no_main_entry(self):
        source = (_INFRA_DIR / "governance_search.py").read_text(encoding="utf-8")
        tree = ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("itertools.pairwise", source)
        self.assertNotIn("zip(strict=", source)
        for node in tree.body:
            if isinstance(node, ast.If):
                names = {sub.id for sub in ast.walk(node.test)
                         if isinstance(sub, ast.Name)}
                consts = {sub.value for sub in ast.walk(node.test)
                          if isinstance(sub, ast.Constant)}
                self.assertFalse("__name__" in names and "__main__" in consts)

    def test_top_level_imports_are_stdlib_only(self):
        tree = ast.parse(
            (_INFRA_DIR / "governance_search.py").read_text(encoding="utf-8"))
        stdlib = {"__future__", "json", "math", "os", "re", "sys", "time"}
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], stdlib)
            elif isinstance(node, ast.ImportFrom):
                self.assertIn((node.module or "").split(".")[0], stdlib)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertNotIn("verify_workflow", imported)

    def test_new_test_modules_are_python39_parseable(self):
        for name in ("test_governance_search.py", "test_citation_origin.py",
                     "test_windows_d2.py"):
            path = _HERE / name
            if not path.exists():
                continue
            source = path.read_text(encoding="utf-8")
            ast.parse(source, feature_version=(3, 9))
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.ImportFrom) and node.module == "itertools":
                    names = {alias.name for alias in node.names}
                    self.assertNotIn("pairwise", names, name)
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "zip"):
                    for keyword in node.keywords:
                        self.assertNotEqual(keyword.arg, "strict", name)


if __name__ == "__main__":
    unittest.main()
