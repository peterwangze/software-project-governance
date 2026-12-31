"""Tests for the read-only progress surface — FEAT-147 (0.104.0 D4).

Covers goal/completed/in_progress/pending/next projections, active-unit
definition (§7.4), zero writes (file hash + mtime unchanged), no-index
operation with D1 index-status mapping, missing governance directory
structured prompt, JSON ≤8KB / text ≤40 lines / budget truncation +
compression, budget-exhaustion fail-safe, CLI end-to-end, and Python 3.9
compatibility.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_governance_progress.py -q
    python -m unittest skills/software-project-governance/infra/tests/test_governance_progress.py
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import governance_progress as gp  # noqa: E402
from git_env import clean_git_env  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _unit(uid, *, task_id=None, status="active", gate="G6",
          gate_status="pending", phase="act", title="", goal="",
          acceptance="", blockers=None, deps=None, active_loop=True,
          root_contract=None, history=None, tier="inner", parent=None):
    return {
        "flow_unit_id": uid,
        "task_id": task_id or uid,
        "title": title or None,
        "goal": goal or ("%s 目标" % uid),
        "acceptance": acceptance or ("%s 验收" % uid),
        "root_contract": root_contract,
        "blockers": list(blockers or []),
        "dependencies": list(deps or []),
        "parent_unit_id": parent,
        "previous_unit_id": None,
        "runtime_status": status,
        "gate_state": {
            "gate_id": gate, "status": gate_status, "evidence_refs": [],
            "last_result": None,
        },
        "loop_state": {
            "active_loop": active_loop, "active_loop_tier": tier,
            "agent_phase": phase, "iteration_within_inner": 0,
            "last_gate_result": None, "last_loop_type": None,
            "loop_count": 0, "fuse": {"max_rounds": 5, "tripped": False},
            "return_to": [],
        },
        "gate_history": list(history or []),
    }


def _plan_text(rows):
    lines = [
        "# 进度夹具项目",
        "",
        "## 项目配置",
        "",
        "- **项目名称**: 进度夹具项目",
        "- **项目目标**: 交付只读进度面并保持零写入",
        "- **Profile**: standard",
        "- **工作流版本**: 0.104.0",
        "",
        "## 优先级一览",
        "",
        "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |",
        "|--------|----|------|----------|----------|----------|------|",
    ]
    for priority, tid, title, status in rows:
        lines.append("| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |" % (
            priority, tid, title, status))
    lines.append("")
    return "\n".join(lines)


def _make_governance(root, *, units=None, tasks=None, session_tasks=None,
                     questions=None, snapshot=None, plan_rows=None):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    rows = plan_rows if plan_rows is not None else [
        ("P1", "FEAT-200", "当前任务", "🔄 进行中 〔op-%s〕" % ("a" * 32)),
        ("P1", "FEAT-201", "后续待办任务", "triaged"),
        ("P1", "FEAT-202", "验证任务", "🔄 进行中"),
        ("P1", "FEAT-203", "评审任务", "待审查"),
        ("P1", "FEAT-204", "复核任务", "🔄 进行中"),
        ("P2", "FIX-301", "已完成任务", "✅ committed 〔op-%s〕" % ("b" * 32)),
        ("P1", "REL-400", "阻塞任务", "⛔ BLOCKED"),
        ("P1", "FIX-302", "仅计划任务", "triaged"),
    ]
    _write(gov / "plan-tracker.md", _plan_text(rows))
    default_units = [
        _unit(
            "FEAT-200", goal="交付 D4 只读进度面", acceptance="一屏目标/完成/在途/待解决/下一步",
            root_contract={
                "unit": "FEAT-200", "intent": "用户要求只读进度面",
                "source": "change-triage/FEAT-200", "acceptance": "验收：零写入且 JSON ≤8KB",
                "authority": "ADR", "criteria": {"a": "x"},
            },
        ),
        _unit("FEAT-201", status="dormant", phase="plan", active_loop=False,
              gate="G6", gate_status="pending", goal="后续待办任务目标"),
        _unit("FEAT-202", status="active", phase="plan", gate="G6",
              gate_status="failed", goal="验证任务目标"),
        _unit("FEAT-203", status="dormant", phase="plan", active_loop=False,
              gate="G6", gate_status="pending", goal="评审任务目标"),
        _unit("FEAT-204", status="active", phase="act", gate="G6",
              gate_status="pending", goal="复核任务目标",
              history=[{"result": "NEEDS_CHANGE", "gate": "G6"}]),
        _unit("FEAT-150", status="completed", phase="review", active_loop=False,
              gate="G6", gate_status="passed", goal="已完成基线",
              history=[{"result": "APPROVED_WITH_NOTES", "gate": "G6"}]),
        _unit("REL-400", status="blocked", phase="plan", active_loop=False,
              gate="G9", gate_status="pending", goal="阻塞任务目标",
              blockers=["blocked by dependency"]),
    ]
    flow_units = list(units) if units is not None else default_units
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "schema_version": 2, "workflow_model": "loop-engineering",
        "flow_units": flow_units,
    }, ensure_ascii=False, indent=2))
    if session_tasks is not None:
        active = {}
        for task_id in session_tasks:
            active[task_id] = {
                "agent_role": "Developer", "spawned_at": "2026-12-31T00:00:00",
                "coordinator_session": "", "target_files": [],
            }
        _write(gov / "agent-locks.json", json.dumps({
            "active_tasks": active, "file_locks": {},
        }, ensure_ascii=False))
    if questions is not None:
        if isinstance(questions, str):
            _write(gov / "pending-questions.json", questions)
        else:
            _write(gov / "pending-questions.json", json.dumps(questions))
    if snapshot is not None:
        _write(gov / "session-snapshot.md", snapshot)
    return gov


def _write_index_corpus(gov):
    _write(gov / "evidence-log.md", (
        "# 当前项目证据记录\n\n"
        "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| EVD-001 | FEAT-200 | 阶段 | 类型 | 治理索引进度测试正文 | loc | dev | 2026-12-30 | G5 | refs[governance_id:DEC-001=resolvable] |\n"))
    _write(gov / "decision-log.md", (
        "# 当前项目决策记录\n\n"
        "| 编号 | 日期 | 主题 | 决策人 | 关联任务 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| DEC-001 | 2026-12-30 | 进度测试决策主题 | Coordinator | FEAT-200 |\n"))
    _write(gov / "risk-log.md", (
        "# 当前项目风险记录\n\n"
        "| 编号 | 日期 | 风险/阻塞描述 | 严重级别 | 关联任务 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| R-001 | 2026-12-30 | 进度测试风险描述 | 低 | FEAT-200 |\n"))


def _tree_snapshot(root):
    snapshot = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        stat = path.stat()
        if path.is_dir():
            snapshot[rel] = ("dir", None, stat.st_mtime_ns)
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[rel] = ("file", digest, stat.st_mtime_ns)
    return snapshot


def _run_cli(args, cwd):
    env = clean_git_env()
    env["PYTHONIOENCODING"] = "utf-8"
    env["GOVERNANCE_ENFORCEMENT"] = ""
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, timeout=60, check=False,
    )
    proc.stdout_bytes = proc.stdout
    proc.stderr_bytes = proc.stderr
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


class ProgressPayloadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_sections_goal_completed_in_progress_pending_next(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        payload = gp.build_progress_payload(self.root)

        self.assertEqual(payload["schema"], "governance-progress/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["deferred"], [])
        self.assertIsInstance(payload["duration_ms"], int)
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertFalse(payload["index"]["pending_rebuild"])

        goal = payload["goal"]
        self.assertEqual(goal["unit_id"], "FEAT-200")
        self.assertEqual(goal["project"], "进度夹具项目")
        self.assertIn("只读进度面", goal["project_goal"])
        self.assertIn("交付 D4 只读进度面", goal["unit_goal"])
        self.assertIn("一屏目标", goal["unit_acceptance"])
        self.assertEqual(goal["root_contract"]["unit"], "FEAT-200")
        self.assertIn("只读进度面", goal["root_contract"]["intent"])
        self.assertIn("零写入", goal["root_contract"]["acceptance"])

        completed = payload["completed"]
        self.assertEqual(completed["units_total"], 7)
        self.assertEqual(completed["units_completed"], 1)
        self.assertEqual(completed["tasks_total"], 8)
        self.assertEqual(completed["tasks_completed"], 1)
        self.assertEqual([u["id"] for u in completed["recent_units"]], ["FEAT-150"])
        self.assertEqual(completed["recent_units"][0]["result"], "APPROVED_WITH_NOTES")

        in_progress = payload["in_progress"]
        active_ids = {item["id"] for item in in_progress["items"]}
        # flow active (pending/failed gates) union plan active union session
        for required in ("FEAT-200", "FEAT-201", "FEAT-202", "FEAT-203",
                         "FEAT-204", "REL-400", "FIX-302"):
            self.assertIn(required, active_ids)
        self.assertNotIn("FEAT-150", active_ids)
        self.assertEqual(in_progress["total"], len(in_progress["items"]))
        self.assertFalse(in_progress["truncated"])
        first = in_progress["items"][0]
        self.assertEqual(first["id"], "FEAT-200")
        self.assertIn("session", first["flags"])
        self.assertEqual(first["status"], "active")
        self.assertEqual(first["phase"], "act")
        self.assertEqual(first["gate"], "G6")
        self.assertEqual(first["gate_status"], "pending")
        self.assertEqual(first["blockers"], [])
        self.assertIn("loop status --unit FEAT-200 --json", first["pointer"])
        # failed gate unit has needs_verdict flag
        failed_item = next(i for i in in_progress["items"] if i["id"] == "FEAT-202")
        self.assertIn("needs_verdict", failed_item["flags"])

        pending = payload["pending"]
        self.assertEqual(pending["questions"]["state"], "absent")
        self.assertEqual(pending["questions"]["total"], 0)
        kinds = {(item["kind"], item["id"]) for item in pending["items"]}
        self.assertIn(("verdict", "FEAT-202"), kinds)
        self.assertIn(("review", "FEAT-204"), kinds)
        self.assertIn(("blocked", "REL-400"), kinds)
        self.assertEqual(pending["total"], len(pending["items"]))

        nxt = payload["next"]
        self.assertEqual(nxt["unit_id"], "FEAT-200")
        self.assertEqual(nxt["action"], "Carry out the planned change.")
        self.assertIn("FEAT-200", nxt["pointer"])

    def test_unit_argument_selects_and_unknown_unit_structured(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        payload = gp.build_progress_payload(self.root, unit="FEAT-201")
        self.assertEqual(payload["goal"]["unit_id"], "FEAT-201")
        self.assertIn("后续待办任务目标", payload["goal"]["unit_goal"])
        self.assertEqual(payload["next"]["unit_id"], "FEAT-201")
        self.assertTrue(payload["next"]["action"])

        missing = gp.build_progress_payload(self.root, unit="NO-SUCH-UNIT")
        self.assertEqual(missing["status"], "unit_not_found")
        self.assertIn("NO-SUCH-UNIT", missing["message"])
        self.assertTrue(missing["remedy"])
        self.assertIn("FEAT-200", missing["available_units"])

    def test_missing_governance_directory_structured_prompt(self):
        empty_root = self.root / "no-gov"
        empty_root.mkdir()
        payload = gp.build_progress_payload(empty_root)
        self.assertEqual(payload["status"], "governance_missing")
        self.assertTrue(payload["degraded"])
        self.assertFalse(payload["governance_present"])
        self.assertIn("治理目录缺失", payload["message"])
        self.assertIn("维护工作区", payload["remedy"])
        self.assertIn("只读导出包", payload["remedy"])
        self.assertEqual(payload["index"]["status"], "governance_missing")
        text = gp.format_text(payload)
        self.assertIn("governance_missing", text)
        self.assertIn("治理目录缺失", text)
        self.assertIn("remedy:", text)
        self.assertLessEqual(len(text.splitlines()), 40)

    def test_questions_summary_without_exposing_text(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        summary = {
            "state": "ok", "total": 2, "blocking": 1,
            "blocking_ids": ["Q-0007"],
            "by_state": {"registered": 1, "asked": 0,
                         "provisional": 0, "parked": 1},
            "oldest_first_seen": "2026-12-01T00:00:00+00:00",
        }
        with mock.patch(
                "checks.question_checks.pending_questions_summary",
                return_value=summary):
            payload = gp.build_progress_payload(self.root)
        questions = payload["pending"]["questions"]
        self.assertEqual(questions["state"], "ok")
        self.assertEqual(questions["total"], 2)
        self.assertEqual(questions["blocking"], 1)
        self.assertEqual(questions["blocking_ids"], ["Q-0007"])
        self.assertEqual(questions["by_state"]["registered"], 1)
        self.assertEqual(payload["pending"]["total"],
                         payload["pending"]["item_total"] + 2)

    def test_malformed_questions_file_is_disclosed_not_fatal(self):
        _make_governance(self.root, session_tasks=["FEAT-200"], questions="{broken")
        payload = gp.build_progress_payload(self.root)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["pending"]["questions"]["state"], "parse_error")
        self.assertEqual(payload["pending"]["questions"]["total"], 0)

    def test_no_index_works_and_never_rebuilds_or_refreshes(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        _write_index_corpus(self.root / ".governance")
        import governance_index
        with mock.patch.object(governance_index, "build_index",
                               side_effect=AssertionError("build_index called")), \
                mock.patch.object(governance_index, "refresh_index",
                                  side_effect=AssertionError("refresh_index called")):
            payload = gp.build_progress_payload(self.root)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertFalse(payload["index"]["index_exists"])
        self.assertTrue(payload["goal"]["unit_goal"])
        self.assertTrue(payload["in_progress"]["items"])
        self.assertFalse((self.root / ".governance" / ".index.sqlite").exists())

    def test_index_status_fresh_stale_corrupt_pending(self):
        gov = _make_governance(self.root, session_tasks=["FEAT-200"])
        _write_index_corpus(gov)
        import governance_index as gi
        import index_lock as il
        built = gi.build_index(str(gov), budget_ms=30000)
        self.assertTrue(built.get("ok"), built)

        before_fresh = _tree_snapshot(self.root)
        payload = gp.build_progress_payload(self.root)
        after_fresh = _tree_snapshot(self.root)
        self.assertEqual(before_fresh, after_fresh)
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertFalse(payload["index"]["degraded"])
        self.assertIn("freshness", payload["index"])

        # stale after mutating a corpus file without refreshing the index
        with (gov / "risk-log.md").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("| R-002 | 2026-12-31 | 新增风险 | 低 | FEAT-200 |\n")
        stale = gp.build_progress_payload(self.root)
        self.assertEqual(stale["index"]["status"], "stale")
        self.assertTrue(stale["index"]["degraded"])
        self.assertGreaterEqual(stale["index"]["freshness"]["changed_count"], 1)

        # corrupt index file
        (gov / ".index.sqlite").write_bytes(b"not a sqlite database")
        corrupt = gp.build_progress_payload(self.root)
        self.assertEqual(corrupt["index"]["status"], "corrupt")
        self.assertTrue(corrupt["index"]["degraded"])

        # pending-rebuild marker wins over the file state
        il.write_pending_marker(str(gov), {"reason": "manual"})
        pending = gp.build_progress_payload(self.root)
        self.assertEqual(pending["index"]["status"], "pending_rebuild")
        self.assertTrue(pending["index"]["pending_rebuild"])
        self.assertEqual(pending["index"]["reason"], "manual")

    def test_index_mapping_covers_d1_states_without_paths(self):
        raw_base = {
            "schema": "governance-index-status/1",
            "index_path": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
            "governance_root": "C:\\Users\\alice\\proj\\.governance",
            "index_exists": True,
            "pending_rebuild": False,
            "capabilities": {"fts5": True, "wal_whitelisted": False,
                             "sqlite_version": "3.50.4", "platform": "win32"},
            "freshness": {"fresh": False, "added_count": 0,
                          "changed_count": 1, "removed_count": 0},
        }
        expected = (
            "missing", "fresh", "stale", "corrupt", "busy",
            "pending_rebuild", "schema_mismatch", "capability_mismatch",
            "wal_uncheckpointed", "readonly_unavailable", "governance_missing",
            "unavailable",
        )
        for state in expected:
            raw = dict(raw_base, status=state)
            if state == "pending_rebuild":
                raw["pending_rebuild"] = True
                raw["pending_marker"] = {
                    "reason": "replace failed",
                    "target": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
                }
            if state == "corrupt":
                raw["error_detail"] = (
                    "unable to open C:\\Users\\alice\\proj\\.governance\\.index.sqlite")
            mapped = gp.map_index_status(raw)
            self.assertEqual(mapped["status"], state)
            self.assertEqual(mapped["mode"], "read_only_status")
            self.assertEqual(mapped["data_source"], "source_projection")
            self.assertIs(mapped["index_used_for_data"], False)
            self.assertNotIn("source_fallback", mapped)
            self.assertEqual(mapped["degraded"], state != "fresh")
            self.assertNotIn("index_path", mapped)
            self.assertNotIn("governance_root", mapped)
            text = str(mapped)
            self.assertNotIn("C:\\Users", text)
            self.assertNotIn("alice", text)
            if state == "corrupt":
                self.assertIn("<path>", mapped["detail"])

    def test_json_cap_text_lines_compression_and_truncation(self):
        units = []
        # session unit (must always remain)
        units.append(_unit("FEAT-900", goal="会话当前单元", acceptance="会话验收",
                           title="会话当前单元标题", root_contract={
                               "unit": "FEAT-900", "intent": "会话目标",
                               "source": "user", "acceptance": "会话验收"}))
        # pending-verdict rows (must be compressed on overflow)
        for idx in range(10):
            units.append(_unit(
                "FIX-9%02d" % idx, status="blocked", phase="plan",
                gate="G6", gate_status="escalated", active_loop=False,
                goal="阻塞单元 %s " % ("目标" * 30),
                blockers=["阻塞原因-%s" % idx, "第二个阻塞-%s" % idx],
                title="阻塞单元标题 %s" % ("长" * 30)))
        # ordinary active units with long titles to force truncation
        for idx in range(60):
            units.append(_unit(
                "FEAT-8%02d" % idx, status="active", phase="act",
                gate="G6", gate_status="pending",
                goal="普通单元 %s %s" % (idx, "目标" * 40),
                title="普通单元标题 %s %s" % (idx, "长" * 30)))
        rows = [("P1", "FEAT-900", "会话当前单元标题", "🔄 进行中")]
        rows += [("P1", "FIX-9%02d" % idx, "阻塞单元 %s" % idx, "triaged")
                 for idx in range(10)]
        rows += [("P2", "FEAT-8%02d" % idx, "普通单元 %s" % idx, "triaged")
                 for idx in range(60)]
        _make_governance(self.root, units=units, plan_rows=rows,
                         session_tasks=["FEAT-900"])
        payload = gp.build_progress_payload(self.root)
        raw_bytes = len(json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(raw_bytes, gp.PAYLOAD_BYTES_LIMIT)
        in_progress = payload["in_progress"]
        self.assertEqual(in_progress["total"], 71)
        self.assertTrue(in_progress["truncated"])
        self.assertEqual(in_progress["omitted"],
                         in_progress["total"] - len(in_progress["items"]))
        self.assertGreater(in_progress["omitted"], 0)
        session = next(i for i in in_progress["items"] if i["id"] == "FEAT-900")
        self.assertIn("session", session["flags"])
        self.assertTrue(any("compact" in item for item in in_progress["items"]))
        compact_items = [i for i in in_progress["items"] if i.get("compact")]
        self.assertTrue(compact_items)
        allowed = {"id", "title", "compact", "session"}
        for item in compact_items:
            self.assertTrue(set(item) <= allowed, item)
        self.assertTrue(in_progress.get("compressed"))
        # pending rows compressed (detail dropped) under pressure
        pending = payload["pending"]
        if pending.get("compressed"):
            self.assertTrue(all("detail" not in i for i in pending["items"]))
        text = gp.format_text(payload)
        self.assertLessEqual(len(text.splitlines()), gp.MAX_TEXT_LINES)
        self.assertIn("in_progress:", text)
        self.assertIn("truncated: true", text)

    def test_enforce_budget_compresses_then_truncates_preserving_session(self):
        payload = {
            "schema": "governance-progress/1",
            "status": "ok",
            "in_progress": {
                "total": 2, "truncated": False, "omitted": 0,
                "compressed": False,
                "items": [
                    {"id": "SESSION-1", "status": "active", "phase": "act",
                     "gate": "G6", "gate_status": "pending", "blockers": [],
                     "title": "会话单元", "pointer": "loop status --unit SESSION-1 --json",
                     "flags": ["session"]},
                    {"id": "VERDICT-1", "status": "blocked", "phase": "plan",
                     "gate": "G6", "gate_status": "escalated",
                     "blockers": ["reason"], "title": "待裁决单元",
                     "pointer": "loop status --unit VERDICT-1 --json",
                     "flags": ["needs_verdict", "blocked"]},
                ],
            },
            "pending": {
                "questions": {"state": "absent", "total": 0},
                "items": [{"kind": "verdict", "id": "VERDICT-1",
                           "title": "待裁决单元", "detail": "blockers: reason"}],
                "total": 1, "truncated": False, "omitted": 0, "compressed": False,
            },
        }
        full = gp._payload_bytes(payload)
        first = _enforce_copy(payload, full - 1)
        self.assertLessEqual(gp._payload_bytes(first), full - 1)
        self.assertTrue(first["in_progress"]["compressed"])
        self.assertFalse(first["in_progress"]["truncated"])
        verdict = next(i for i in first["in_progress"]["items"]
                       if i["id"] == "VERDICT-1")
        self.assertTrue(verdict.get("compact"))
        self.assertTrue(set(verdict) <= {"id", "title", "compact", "session"})
        session = next(i for i in first["in_progress"]["items"]
                       if i["id"] == "SESSION-1")
        self.assertIn("pointer", session)
        self.assertTrue(all("detail" not in i for i in first["pending"]["items"]))

        compressed_size = gp._payload_bytes(first)
        limit = compressed_size - 120
        second = _enforce_copy(first, limit)
        self.assertLessEqual(gp._payload_bytes(second), limit)
        self.assertTrue(second["in_progress"]["truncated"])
        self.assertEqual(second["in_progress"]["total"], 2)
        self.assertEqual(second["in_progress"]["omitted"], 1)
        self.assertEqual(second["in_progress"]["omitted_pending_verdict"], 1)
        self.assertEqual([i["id"] for i in second["in_progress"]["items"]],
                         ["SESSION-1"])
        self.assertTrue(second["in_progress"]["items"][0].get("compact"))
        self.assertTrue(second["in_progress"]["items"][0].get("session"))
        self.assertEqual(second["pending"]["total"], 1)
        self.assertTrue(any(
            "minimal payload fallback" in note
            for note in (second.get("notes") or [])))

    def test_budget_zero_and_partial_timeout_failsafe(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        exhausted = gp.build_progress_payload(self.root, budget_ms=0)
        self.assertEqual(exhausted["status"], "ok")
        self.assertTrue(exhausted.get("partial"))
        sections = [item["section"] for item in exhausted["deferred"]]
        self.assertEqual(sections[0], "index")
        self.assertIn("goal", sections)
        self.assertTrue(all(item["reason"] == "budget_exhausted"
                            for item in exhausted["deferred"]))
        self.assertNotIn("goal", exhausted)

        calls = {"count": 0}

        def clock():
            calls["count"] += 1
            return 1.0 if calls["count"] <= 2 else 50.0

        partial = gp.build_progress_payload(
            self.root, budget_ms=3000, started=0.0, clock=clock)
        self.assertIn("index", partial)
        self.assertNotIn("plan", partial)
        self.assertNotIn("goal", partial)
        self.assertEqual(partial["deferred"][0]["section"], "plan")
        self.assertTrue(partial.get("partial"))

    def test_zero_write_hashes_mtimes_and_no_index_build(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        before = _tree_snapshot(self.root)
        payload = gp.build_progress_payload(self.root)
        _ = gp.format_text(payload)
        proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress", "--format", "json"],
            self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(len(proc.stdout_bytes), gp.MAX_JSON_BYTES)
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)
        self.assertNotIn(".governance/.index.sqlite", after)

    def test_session_snapshot_fallback_next_when_no_active_units(self):
        units = [_unit("FEAT-150", status="completed", phase="review",
                       active_loop=False, gate="G6", gate_status="passed")]
        _make_governance(
            self.root, units=units,
            plan_rows=[("P2", "FIX-301", "已完成任务", "✅ committed")],
            snapshot="# 会话快照\n\n## 四、下一步（按序）\n\n1. 按会话快照推进下一交付项\n")
        payload = gp.build_progress_payload(self.root)
        self.assertIsNone(payload["goal"]["unit_id"])
        self.assertEqual(payload["in_progress"]["total"], 0)
        self.assertEqual(payload["next"]["unit_id"], None)
        self.assertIn("会话快照", payload["next"]["action"])
        self.assertEqual(payload["next"]["source"], "session-snapshot.md")

    def test_withdrawn_unit_excluded_from_active_and_in_progress(self):
        units = [
            _unit("WITH-1", status="withdrawn", phase="reflect",
                  active_loop=False, gate="G6", gate_status="withdrawn",
                  goal="已撤回单元目标"),
            _unit("DONE-1", status="completed", phase="reflect",
                  active_loop=False, gate="G6", gate_status="passed"),
        ]
        _make_governance(
            self.root, units=units,
            plan_rows=[("P2", "DONE-1", "已完成任务", "✅ committed")],
            snapshot="# 会话快照\n\n## 四、下一步（按序）\n\n1. 按会话快照推进\n")
        payload = gp.build_progress_payload(self.root)
        self.assertEqual(payload["in_progress"]["total"], 0)
        self.assertEqual(payload["in_progress"]["items"], [])
        self.assertIsNone(payload["goal"]["unit_id"])
        self.assertNotIn("WITH-1", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(payload["next"]["source"], "session-snapshot.md")

    def test_multi_session_budget_priority_disclosure_and_stdout(self):
        units = []
        session = []
        for idx in range(30):
            uid = "SESS-%02d" % idx
            units.append(_unit(
                uid, status="active", phase="act", gate="G6",
                gate_status="pending", deps=["DEP-MISSING"],
                goal="会话目标 %02d %s" % (idx, "目标" * 40),
                title="会话长标题 %02d %s" % (idx, "长" * 40)))
            session.append(uid)
        for idx in range(5):
            units.append(_unit(
                "VERD-%02d" % idx, status="blocked", phase="plan",
                active_loop=False, gate="G6", gate_status="escalated",
                blockers=["阻塞原因"], title="待裁决单元 %02d" % idx))
        for idx in range(10):
            units.append(_unit(
                "ORD-%02d" % idx, status="active", phase="plan",
                gate="G6", gate_status="pending",
                title="普通单元 %02d" % idx))
        _make_governance(self.root, units=units,
                         plan_rows=[("P2", "DONE-01", "已完成", "✅ committed")],
                         session_tasks=session)
        payload = gp.build_progress_payload(self.root)
        self.assertEqual(gp.PAYLOAD_BYTES_LIMIT, gp.MAX_JSON_BYTES - 2)
        self.assertLessEqual(gp._payload_bytes(payload), gp.PAYLOAD_BYTES_LIMIT)
        serialized = json.dumps(payload, ensure_ascii=False,
                                separators=(",", ":"))
        raw_lf = (serialized + "\n").encode("utf-8")
        raw_crlf = (serialized + "\r\n").encode("utf-8")
        self.assertLessEqual(len(raw_lf), gp.MAX_JSON_BYTES)
        self.assertLessEqual(len(raw_crlf), gp.MAX_JSON_BYTES)
        in_progress = payload["in_progress"]
        self.assertEqual(in_progress["total"], 45)
        self.assertTrue(in_progress["truncated"])
        self.assertEqual(in_progress["omitted"],
                         in_progress["total"] - len(in_progress["items"]))
        items = in_progress["items"]
        self.assertTrue(items)
        self.assertEqual(items[0]["id"], "SESS-00")
        self.assertTrue(items[0].get("compact"))
        self.assertTrue(items[0].get("session"))
        # priority order: session rows before non-session rows; verdict before ordinary
        seen_non_session = False
        seen_ordinary = False
        for item in items:
            if item.get("session"):
                self.assertFalse(seen_non_session, item)
            else:
                seen_non_session = True
                if item["id"].startswith("ORD-"):
                    seen_ordinary = True
                elif item["id"].startswith("VERD-"):
                    self.assertFalse(seen_ordinary, item)
        self.assertTrue(in_progress.get("compressed"))
        if any(i["id"].startswith("VERD-") for i in items):
            self.assertEqual(in_progress.get("omitted_pending_verdict"),
                             5 - sum(1 for i in items if i["id"].startswith("VERD-")))
        else:
            self.assertEqual(in_progress.get("omitted_pending_verdict"), 5)
        if in_progress.get("omitted_session_count"):
            self.assertGreater(in_progress["omitted_session_count"], 0)
            shown_sessions = sum(1 for i in items if i.get("session"))
            self.assertEqual(shown_sessions,
                             30 - in_progress["omitted_session_count"])
            self.assertGreaterEqual(shown_sessions, 1)
        proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress",
             "--format", "json"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(len(proc.stdout_bytes), gp.MAX_JSON_BYTES)
        cli_payload = json.loads(proc.stdout)
        self.assertEqual(cli_payload["status"], "ok")
        self.assertEqual(cli_payload["in_progress"]["total"], 45)
        text = gp.format_text(payload)
        self.assertLessEqual(len(text.splitlines()), gp.MAX_TEXT_LINES)

    def test_unit_not_found_budget_and_available_unit_limits(self):
        units = []
        for idx in range(15):
            units.append(_unit("UNIT-%02d" % idx, status="active",
                               phase="act", gate="G6", gate_status="pending",
                               title="活跃 %02d" % idx))
        _make_governance(self.root, units=units,
                         plan_rows=[("P2", "DONE-01", "已完成", "✅ committed")],
                         session_tasks=["UNIT-00"])
        payload = gp.build_progress_payload(self.root, unit="NO-SUCH-UNIT")
        self.assertEqual(payload["status"], "unit_not_found")
        self.assertLessEqual(len(payload["available_units"]), 10)
        self.assertEqual(payload["available_total"], 15)
        self.assertLessEqual(gp._payload_bytes(payload), gp.PAYLOAD_BYTES_LIMIT)

        special = {
            "schema": "governance-progress/1",
            "generated_at": "2026-12-31T00:00:00Z",
            "budget_ms": 3000, "duration_ms": 5,
            "status": "unit_not_found", "degraded": True,
            "unit_id": "NO-SUCH-UNIT",
            "message": "未找到工作单元或任务：%s" % ("长" * 200),
            "remedy": "用 --unit <id> 选择 " + ("长" * 200),
            "available_units": ["AVAILABLE-%03d-%s" % (idx, "X" * 60)
                                for idx in range(40)],
            "available_total": 40, "deferred": [],
        }
        out = _enforce_copy(special, gp.PAYLOAD_BYTES_LIMIT)
        self.assertLessEqual(gp._payload_bytes(out), gp.PAYLOAD_BYTES_LIMIT)
        self.assertEqual(out.get("status"), "unit_not_found")
        if "available_units" in out:
            self.assertLessEqual(len(out["available_units"]), 40)
            self.assertEqual(out.get("available_total"), 40)
            if len(out["available_units"]) < 40:
                self.assertTrue(out.get("available_units_truncated"))
                self.assertEqual(out.get("available_omitted"),
                                 40 - len(out["available_units"]))

    def test_question_exception_detail_is_sanitized(self):
        _make_governance(self.root, session_tasks=["FEAT-200"])
        message = "cannot read C:\\Users\\alice\\proj\\.governance\\pending-questions.json"
        with mock.patch(
                "checks.question_checks.pending_questions_summary",
                side_effect=RuntimeError(message)):
            payload = gp.build_progress_payload(self.root)
        questions = payload["pending"]["questions"]
        self.assertEqual(questions["state"], "unavailable")
        self.assertIn("<path>", questions["detail"])
        self.assertNotIn("alice", questions["detail"])
        self.assertNotIn("C:", questions["detail"])
        self.assertLessEqual(gp._payload_bytes(payload), gp.PAYLOAD_BYTES_LIMIT)

    def test_text_over_40_lines_is_truncated_with_disclosure(self):
        items = [
            {"id": "UNIT-%02d" % idx, "status": "active", "phase": "act",
             "gate": "G6", "gate_status": "pending", "blockers": [],
             "title": "单元 %02d" % idx, "pointer": "loop status --unit X --json",
             "flags": ["session"] if idx == 0 else []}
            for idx in range(20)
        ]
        pending_items = [
            {"kind": "verdict", "id": "VERD-%02d" % idx,
             "title": "待决 %02d" % idx, "detail": "detail"}
            for idx in range(10)
        ]
        payload = {
            "schema": "governance-progress/1",
            "generated_at": "2026-12-31T00:00:00Z",
            "budget_ms": 3000, "duration_ms": 1, "status": "ok",
            "index": {"status": "missing", "degraded": True,
                      "data_source": "source_projection"},
            "goal": {"unit_id": "UNIT-00", "unit_goal": "目标",
                     "unit_acceptance": "验收", "project_goal": "项目目标"},
            "completed": {"units_total": 2, "units_completed": 1,
                          "tasks_total": 2, "tasks_completed": 1,
                          "recent_units": [{"id": "DONE-01"}]},
            "in_progress": {"total": 20, "truncated": True, "omitted": 0,
                            "items": items},
            "pending": {"total": 10, "truncated": True, "omitted": 0,
                        "questions": {"state": "ok", "total": 1,
                                      "blocking": 1,
                                      "blocking_ids": ["Q-0001"]},
                        "items": pending_items},
            "next": {"unit_id": "UNIT-00", "action": "下一步",
                     "source": "src", "pointer": "ptr"},
            "deferred": [{"section": "index", "reason": "budget_exhausted"}] * 5,
            "notes": ["n1", "n2", "n3"],
        }
        lines = gp.format_text(payload).splitlines()
        self.assertLessEqual(len(lines), gp.MAX_TEXT_LINES)
        self.assertEqual(len(lines), gp.MAX_TEXT_LINES)
        self.assertIn("text truncated to 40 lines", lines[-1])


def _enforce_copy(payload, limit):
    return gp._enforce_projection_budget(copy.deepcopy(payload), limit=limit)


class Python39AndEntryTests(unittest.TestCase):
    def test_module_is_python39_compatible_stdlib_and_no_main_entry(self):
        source = (_INFRA_DIR / "governance_progress.py").read_text(encoding="utf-8")
        tree = ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("itertools.pairwise", source)
        self.assertNotIn("zip(strict=", source)
        self.assertNotIn("Zip(strict=", source)
        for node in tree.body:
            if isinstance(node, ast.If):
                names = {sub.id for sub in ast.walk(node.test)
                         if isinstance(sub, ast.Name)}
                consts = {sub.value for sub in ast.walk(node.test)
                          if isinstance(sub, ast.Constant)}
                self.assertFalse("__name__" in names and "__main__" in consts)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertNotIn("verify_workflow", imported)

    def test_top_level_imports_are_stdlib_and_pure_task_priority_peer(self):
        tree = ast.parse((_INFRA_DIR / "governance_progress.py").read_text(encoding="utf-8"))
        # task_priority is the local pure dependency/status peer (stdlib-only
        # imports, no I/O) holding the REL-108 S25 single completion predicate.
        # P11 (FEAT-146 D3): index_status_view is the shared read-only
        # index-status leaf extracted from this module (design §5); importing
        # it keeps D4 output/behaviour byte-identical while bootstrap and
        # `loop status --brief` reuse the same mapping (stdlib-only leaf).
        stdlib = {
            "__future__", "datetime", "json", "re", "sys", "time", "pathlib",
            "task_priority", "index_status_view",
        }
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], stdlib)
            elif isinstance(node, ast.ImportFrom):
                self.assertIn((node.module or "").split(".")[0], stdlib)

    def test_new_test_modules_are_python39_parseable_without_310_only_apis(self):
        """Static guard for the D4 test modules (CI 3.9 actually executes them)."""
        for name in ("test_governance_progress.py", "test_windows_d4.py"):
            source = (_HERE / name).read_text(encoding="utf-8")
            tree = ast.parse(source, feature_version=(3, 9))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "itertools":
                    names = {alias.name for alias in node.names}
                    self.assertNotIn("pairwise", names, name)
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "zip"):
                    for keyword in node.keywords:
                        self.assertNotEqual(keyword.arg, "strict", name)
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "write_text"):
                    for keyword in node.keywords:
                        self.assertNotEqual(
                            keyword.arg, "newline",
                            "%s uses Path.write_text(newline=), Python 3.10+" % name)


class CliEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_governance(self.root, session_tasks=["FEAT-200"])

    def test_cli_json_text_default_and_unit(self):
        json_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress", "--format", "json"],
            self.root)
        self.assertEqual(json_proc.returncode, 0, json_proc.stderr)
        payload = json.loads(json_proc.stdout)
        self.assertEqual(payload["schema"], "governance-progress/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["goal"]["unit_id"], "FEAT-200")
        self.assertLessEqual(len(json_proc.stdout_bytes), 8192)
        self.assertNotIn(str(self.root), json_proc.stdout)

        text_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress", "--format", "text"],
            self.root)
        self.assertEqual(text_proc.returncode, 0, text_proc.stderr)
        self.assertTrue(text_proc.stdout.startswith("=== Governance Progress"))
        self.assertLessEqual(len(text_proc.stdout.splitlines()), 40)
        self.assertIn("in_progress:", text_proc.stdout)

        default_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress"], self.root)
        self.assertEqual(default_proc.returncode, 0, default_proc.stderr)
        self.assertTrue(default_proc.stdout.startswith("=== Governance Progress"))

        unit_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress",
             "--unit", "FEAT-201", "--format", "json"], self.root)
        self.assertEqual(unit_proc.returncode, 0, unit_proc.stderr)
        self.assertEqual(json.loads(unit_proc.stdout)["goal"]["unit_id"], "FEAT-201")

        bad_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress",
             "--unit", "NO-SUCH", "--format", "json"], self.root)
        self.assertEqual(bad_proc.returncode, 2)
        bad_payload = json.loads(bad_proc.stdout)
        self.assertEqual(bad_payload["status"], "unit_not_found")
        self.assertNotIn("error", bad_payload)

    def test_cli_missing_governance_and_budget_zero(self):
        empty_root = self.root / "empty"
        empty_root.mkdir()
        missing = _run_cli(
            ["--project-root", str(empty_root), "governance-progress", "--format", "json"],
            empty_root)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        payload = json.loads(missing.stdout)
        self.assertEqual(payload["status"], "governance_missing")
        self.assertIn("维护工作区", payload["remedy"])
        missing_text = _run_cli(
            ["--project-root", str(empty_root), "governance-progress", "--format", "text"],
            empty_root)
        self.assertEqual(missing_text.returncode, 0)
        self.assertIn("治理目录缺失", missing_text.stdout)

        zero = _run_cli(
            ["--project-root", str(self.root), "governance-progress",
             "--budget-ms", "0", "--format", "json"], self.root)
        self.assertEqual(zero.returncode, 0, zero.stderr)
        zero_payload = json.loads(zero.stdout)
        self.assertTrue(zero_payload["deferred"])
        self.assertEqual(zero_payload["deferred"][0]["reason"], "budget_exhausted")


if __name__ == "__main__":
    unittest.main()
