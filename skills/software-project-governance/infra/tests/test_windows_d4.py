"""D4 Windows CI slice tests (discovered by test_windows_*.py rule).

Cross-platform runnable; exercises the read-only progress surface with
temporary projects, zero-write hash/mtime checks, budget fail-safe, no-index
status, missing-governance structured prompt, and CLI end-to-end from an
unrelated cwd with Windows-style paths.

Run:
    python -m unittest test_windows_d4 -v
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


def _unit(uid, *, status="active", phase="act", gate="G6",
          gate_status="pending", title="", goal="", acceptance="",
          blockers=None, active_loop=True, history=None):
    acceptance = acceptance or ("%s 验收" % uid)
    return {
        "flow_unit_id": uid, "task_id": uid, "title": title or None,
        "goal": goal or ("%s 目标" % uid), "acceptance": acceptance,
        "root_contract": {
            "unit": uid, "intent": "目标意图", "source": "user",
            "acceptance": acceptance,
        },
        "blockers": list(blockers or []), "dependencies": [],
        "parent_unit_id": None, "previous_unit_id": None,
        "runtime_status": status,
        "gate_state": {"gate_id": gate, "status": gate_status,
                       "evidence_refs": [], "last_result": None},
        "loop_state": {
            "active_loop": active_loop, "active_loop_tier": "inner",
            "agent_phase": phase, "iteration_within_inner": 0,
            "last_gate_result": None, "last_loop_type": None,
            "loop_count": 0, "fuse": {"max_rounds": 5, "tripped": False},
            "return_to": [],
        },
        "gate_history": list(history or []),
    }


def _make_project(root, *, units=None, session=None, rows=None):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    rows = rows or [
        ("P1", "FEAT-500", "当前进度任务", "🔄 进行中"),
        ("P1", "FEAT-501", "待办进度任务", "triaged"),
        ("P2", "FIX-601", "已完成进度任务", "✅ committed"),
        ("P1", "REL-600", "阻塞进度任务", "⛔ BLOCKED"),
    ]
    lines = [
        "# Windows D4 夹具", "", "## 项目配置", "",
        "- **项目名称**: Windows 进度夹具",
        "- **项目目标**: 只读进度面在 Windows 上零写入可运行",
        "- **Profile**: standard",
        "- **工作流版本**: 0.104.0", "",
        "## 优先级一览", "",
        "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |",
        "|--------|----|------|----------|----------|----------|------|",
    ]
    for priority, tid, title, status in rows:
        lines.append("| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |" % (
            priority, tid, title, status))
    lines.append("")
    _write(gov / "plan-tracker.md", "\n".join(lines))
    units = units or [
        _unit("FEAT-500", goal="当前进度任务目标", acceptance="一屏呈现目标/完成/在途/待决/下一步"),
        _unit("FEAT-501", status="dormant", phase="plan", active_loop=False),
        _unit("FIX-601", status="completed", phase="reflect", active_loop=False,
              gate="G6", gate_status="passed",
              history=[{"result": "APPROVED_WITH_NOTES", "gate": "G6"}]),
        _unit("REL-600", status="blocked", phase="plan", active_loop=False,
              gate="G9", gate_status="pending", blockers=["阻塞原因"]),
    ]
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "schema_version": 2, "workflow_model": "flow-unit-runtime",
        "units": [], "flow_units": units,
    }, ensure_ascii=False))
    if session:
        active = {
            task: {
                "agent_role": "Developer", "spawned_at": "2026-12-31T00:00:00",
                "coordinator_session": "", "target_files": [],
            } for task in session
        }
        _write(gov / "agent-locks.json", json.dumps({
            "active_tasks": active, "file_locks": {}}, ensure_ascii=False))
    return gov


def _tree_snapshot(root):
    state = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        st = path.stat()
        if path.is_dir():
            state[rel] = ("dir", None, st.st_mtime_ns)
        else:
            state[rel] = (
                "file", hashlib.sha256(path.read_bytes()).hexdigest(),
                st.st_mtime_ns)
    return state


def _run_cli(args, cwd):
    env = clean_git_env()
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, timeout=90, check=False,
    )
    proc.stdout_bytes = proc.stdout
    proc.stderr_bytes = proc.stderr
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


class WindowsD4ProgressTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "progress project"
        self.root.mkdir(parents=True)

    def test_payload_smoke_on_windows_paths(self):
        _make_project(self.root, session=["FEAT-500"])
        payload = gp.build_progress_payload(self.root)
        self.assertEqual(payload["schema"], "governance-progress/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["goal"]["unit_id"], "FEAT-500")
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertEqual(payload["next"]["action"], "Carry out the planned change.")
        self.assertTrue(payload["in_progress"]["items"])
        self.assertTrue(payload["pending"]["items"])
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertLessEqual(
            len(serialized.encode("utf-8")), gp.PAYLOAD_BYTES_LIMIT)
        self.assertLessEqual(
            len((serialized + "\r\n").encode("utf-8")), gp.MAX_JSON_BYTES)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn(str(self.root.resolve()), serialized)
        text = gp.format_text(payload)
        self.assertLessEqual(len(text.splitlines()), gp.MAX_TEXT_LINES)
        self.assertNotIn(str(self.root), text)

    def test_zero_write_and_cli_end_to_end_with_spaces(self):
        _make_project(self.root, session=["FEAT-500"])
        before = _tree_snapshot(self.root)
        unrelated = Path(self._tmp.name) / "cwd"
        unrelated.mkdir()
        json_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress", "--format", "json"],
            unrelated)
        self.assertEqual(json_proc.returncode, 0, json_proc.stderr)
        payload = json.loads(json_proc.stdout)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["goal"]["unit_id"], "FEAT-500")
        self.assertLessEqual(len(json_proc.stdout_bytes), 8192)
        self.assertNotIn(str(self.root), json_proc.stdout)
        text_proc = _run_cli(
            ["--project-root", str(self.root), "governance-progress", "--format", "text"],
            unrelated)
        self.assertEqual(text_proc.returncode, 0, text_proc.stderr)
        self.assertTrue(text_proc.stdout.startswith("=== Governance Progress"))
        self.assertLessEqual(len(text_proc.stdout.splitlines()), 40)
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)
        self.assertFalse((self.root / ".governance" / ".index.sqlite").exists())

    def test_no_index_budget_zero_and_missing_governance(self):
        _make_project(self.root, session=["FEAT-500"])
        budget = _run_cli(
            ["--project-root", str(self.root), "governance-progress",
             "--budget-ms", "0", "--format", "json"], self.root)
        self.assertEqual(budget.returncode, 0, budget.stderr)
        payload = json.loads(budget.stdout)
        self.assertTrue(payload["deferred"])
        self.assertEqual(payload["deferred"][0]["reason"], "budget_exhausted")

        empty = Path(self._tmp.name) / "empty project"
        empty.mkdir()
        missing = _run_cli(
            ["--project-root", str(empty), "governance-progress", "--format", "json"],
            empty)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        missing_payload = json.loads(missing.stdout)
        self.assertEqual(missing_payload["status"], "governance_missing")
        self.assertIn("维护工作区", missing_payload["remedy"])
        missing_text = _run_cli(
            ["--project-root", str(empty), "governance-progress", "--format", "text"],
            empty)
        self.assertEqual(missing_text.returncode, 0, missing_text.stderr)
        self.assertIn("治理目录缺失", missing_text.stdout)

    def test_index_mapping_sanitizes_windows_paths(self):
        raw = {
            "status": "pending_rebuild",
            "index_path": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
            "governance_root": "C:\\Users\\alice\\proj\\.governance",
            "index_exists": True,
            "pending_rebuild": True,
            "pending_marker": {
                "reason": "replace failed C:\\Users\\alice\\proj\\.governance\\x",
            },
            "error_detail": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
        }
        mapped = gp.map_index_status(raw)
        self.assertEqual(mapped["status"], "pending_rebuild")
        self.assertNotIn("index_path", mapped)
        self.assertNotIn("governance_root", mapped)
        serialized = json.dumps(mapped, ensure_ascii=False)
        self.assertNotIn("C:\\\\Users", serialized)
        self.assertNotIn("alice", serialized)
        self.assertTrue(mapped["pending_rebuild"])
        for state in ("missing", "fresh", "stale", "corrupt", "busy"):
            mapped_state = gp.map_index_status(dict(raw, status=state))
            self.assertEqual(mapped_state["status"], state)
            self.assertEqual(mapped_state["degraded"], state != "fresh")

    def test_truncation_limits_hold_under_many_units(self):
        units = [_unit("FEAT-700", goal="会话单元", title="会话单元")]
        rows = [("P1", "FEAT-700", "会话单元", "🔄 进行中")]
        for idx in range(50):
            uid = "FIX-7%02d" % idx
            units.append(_unit(
                uid, status="active", phase="act",
                goal=("%s " % uid) + "目标" * 40, title=("长标题 " * 20)))
            rows.append(("P2", uid, "长标题 %s" % uid, "triaged"))
        _make_project(self.root, units=units, rows=rows, session=["FEAT-700"])
        payload = gp.build_progress_payload(self.root)
        self.assertLessEqual(
            len(json.dumps(payload, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")),
            gp.PAYLOAD_BYTES_LIMIT)
        in_progress = payload["in_progress"]
        self.assertEqual(in_progress["total"], 51)
        self.assertTrue(in_progress["truncated"])
        self.assertTrue(any(
            item["id"] == "FEAT-700" and
            ("session" in item.get("flags", []) or item.get("session"))
            for item in in_progress["items"]))
        self.assertEqual(in_progress["omitted"],
                         in_progress["total"] - len(in_progress["items"]))
        text = gp.format_text(payload)
        self.assertLessEqual(len(text.splitlines()), gp.MAX_TEXT_LINES)


if __name__ == "__main__":
    unittest.main()
