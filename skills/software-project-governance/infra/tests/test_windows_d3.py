"""D3 Windows CI slice tests (discovered by the test_windows_*.py rule).

Cross-platform runnable; exercises the D3 bootstrap compact index and
``loop status --brief`` on Windows-style paths with spaces, CRLF byte
budgets (raw stdout), governance-missing, index path redaction, running
from an unrelated cwd, and zero writes.

Run:
    python -m unittest test_windows_d3 -v
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import bootstrap_aggregate as ba  # noqa: E402
import bootstrap_compact_index as bci  # noqa: E402
import index_status_view as isv  # noqa: E402
import loop_status_brief as lsb  # noqa: E402
from git_env import clean_git_env  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _unit(uid, *, status="active", gate="G6", gate_status="pending",
          phase="act", title="", goal="", acceptance="", blockers=None,
          active_loop=True):
    acceptance = acceptance or ("%s 验收" % uid)
    return {
        "acceptance": acceptance,
        "acceptance_command": None,
        "blockers": list(blockers or []),
        "delivery_contract_sha256": None,
        "delivery_goal": None,
        "dependencies": [],
        "entry_gate": gate,
        "entry_tier": "inner",
        "expected_output": None,
        "flow_unit_id": uid,
        "gate_state": {"evidence_refs": [], "gate_id": gate,
                       "last_result": None, "status": gate_status},
        "goal": goal or ("%s 目标" % uid),
        "loop_state": {
            "active_loop": active_loop, "active_loop_tier": "inner",
            "agent_phase": phase, "cas_version": 0,
            "fuse": {"max_rounds": 5, "tripped": False},
            "iteration_within_inner": 0, "last_gate_result": None,
            "last_loop_type": None, "loop_count": 0,
            "pause_points_active": [],
        },
        "parent_unit_id": None,
        "previous_unit_id": None,
        "release_reviewer": None,
        "release_version": None,
        "root_contract": {
            "acceptance": acceptance, "authority": "未指定",
            "criteria": {"acceptance": acceptance},
            "intent": goal or ("%s 目标" % uid), "source": "unit-goal",
            "unit": uid,
        },
        "runtime_status": status,
        "task_id": uid,
    }


def _make_project(root, *, units=None, rows=None, session=None):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    rows = rows if rows is not None else [
        ("P1", "FEAT-500", "当前任务", "🔄 进行中"),
        ("P1", "FEAT-501", "待办任务", "triaged"),
    ]
    lines = [
        "# Windows D3 夹具", "", "## 项目配置", "",
        "- **项目名称**: Windows 紧凑索引夹具",
        "- **项目目标**: D3 读面在 Windows 路径上可运行",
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
    units = units if units is not None else [
        _unit("FEAT-500", goal="当前任务目标", acceptance="验收当前任务"),
        _unit("FEAT-501", status="dormant", phase="plan",
              active_loop=False),
    ]
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "contract_source": "loop-runtime-contract-v2",
        "flow_units": units,
        "origin": "native-loop",
        "runtime_contract": "loop-runtime-contract/v2",
        "runtime_scope": "loop-engineering-runtime",
        "schema_version": "2.0",
        "workflow_model": "loop-engineering",
    }, ensure_ascii=False))
    if session:
        active = {
            task: {
                "agent_role": "Developer",
                "spawned_at": "2026-12-31T00:00:00",
                "coordinator_session": "",
                "target_files": [],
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
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, timeout=120,
        check=False)
    proc.stdout_bytes = proc.stdout
    proc.stderr_bytes = proc.stderr
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


def _normalized_body(raw_bytes):
    data = raw_bytes.replace(b"\r\n", b"\n")
    if data.endswith(b"\n"):
        data = data[:-1]
    return data


class WindowsD3Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "d3 project with spaces"
        self.root.mkdir(parents=True)
        self.cwd = Path(self._tmp.name) / "unrelated cwd"
        self.cwd.mkdir()

    def test_bootstrap_windows_paths_crlf_budget_and_zero_writes(self):
        units = []
        rows = []
        for index in range(40):
            uid = "FEAT-%03d" % (700 + index)
            units.append(_unit(
                uid, title="长标题 " * 20, goal="目标" * 300,
                acceptance="验收" * 150, blockers=["阻塞" * 40]))
            rows.append(("P1", uid, "长任务 %d" % index, "🔄 进行中"))
        _make_project(self.root, units=units, rows=rows,
                      session=["FEAT-700"])
        before = _tree_snapshot(self.root)
        proc = _run_cli(
            ["--project-root", str(self.root), "governance-bootstrap",
             "--format", "json"], self.cwd)
        text_proc = _run_cli(
            ["--project-root", str(self.root), "governance-bootstrap",
             "--format", "text"], self.cwd)
        after = _tree_snapshot(self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(len(proc.stdout_bytes), 8192)
        self.assertLessEqual(
            ba._payload_bytes(json.loads(proc.stdout)), 8190)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["schema"], "governance-bootstrap/4")
        self.assertEqual(payload["governance"]["status"], "ok")
        self.assertEqual(payload["active_index"]["state"], "ok")
        self.assertEqual(payload["active_index"]["total"], 40)
        self.assertIn("index", payload)
        self.assertEqual(payload["index"]["mode"], "read_only_status")
        self.assertEqual(text_proc.returncode, 0, text_proc.stderr)
        self.assertLessEqual(len(text_proc.stdout.splitlines()), 40)
        self.assertIn("active_index: total 40", text_proc.stdout)
        self.assertEqual(before, after)
        self.assertFalse((self.root / ".governance" / ".index.sqlite").exists())

    def test_brief_windows_paths_crlf_budget_and_default_unchanged(self):
        units = [_unit(
            "FEAT-500", goal="当前任务目标" * 50,
            acceptance="验收当前任务", blockers=["阻塞" * 80] * 5)]
        _make_project(self.root, units=units, rows=[
            ("P1", "FEAT-500", "当前任务", "🔄 进行中")],
            session=["FEAT-500"])
        before = _tree_snapshot(self.root)
        outcomes = {}
        for name, extra in (
                ("text", ["--brief"]),
                ("json", ["--brief", "--json"]),
                ("format_json", ["--brief", "--format", "json"]),
                ("default", []),
                ("default_json", ["--json"])):
            proc = _run_cli(
                ["--project-root", str(self.root), "loop", "status"] + extra,
                self.cwd)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outcomes[name] = proc
        after = _tree_snapshot(self.root)
        for name in ("text", "json", "format_json"):
            proc = outcomes[name]
            self.assertLessEqual(len(proc.stdout_bytes), 2500)
            body = _normalized_body(proc.stdout_bytes)
            if name != "text":
                payload = json.loads(body)
                self.assertEqual(payload["bytes"], len(body))
                self.assertTrue(body.startswith(
                    b'{"schema":"loop-status-brief/1"'))
                self.assertEqual(payload["unit"], "FEAT-500")
        self.assertEqual(outcomes["json"].stdout_bytes,
                         outcomes["format_json"].stdout_bytes)
        self.assertEqual(outcomes["text"].stdout_bytes.count(b"\n") <= 7, True)
        default_body = _normalized_body(outcomes["default"].stdout_bytes)
        self.assertEqual(default_body, _normalized_body(
            outcomes["default_json"].stdout_bytes))
        self.assertEqual(json.loads(default_body)["units"][0]["flow_unit_id"],
                         "FEAT-500")
        self.assertNotIn(b"loop-status-brief", default_body)
        self.assertEqual(before, after)
        self.assertFalse((self.root / ".governance" / ".index.sqlite").exists())

    def test_governance_missing_windows_path(self):
        empty = Path(self._tmp.name) / "empty project with spaces"
        empty.mkdir()
        bootstrap = _run_cli(
            ["--project-root", str(empty), "governance-bootstrap",
             "--format", "json"], self.cwd)
        brief = _run_cli(
            ["--project-root", str(empty), "loop", "status", "--brief",
             "--json"], self.cwd)
        brief_text = _run_cli(
            ["--project-root", str(empty), "loop", "status", "--brief"],
            self.cwd)
        self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)
        payload = json.loads(bootstrap.stdout)
        self.assertEqual(payload["schema"], "governance-bootstrap/4")
        self.assertEqual(payload["governance"]["status"], "governance_missing")
        self.assertIn("维护工作区", payload["governance"]["remedy"])
        self.assertEqual(payload["active_index"]["state"],
                         "governance_missing")
        self.assertEqual(payload["active_index"]["total"], 0)
        self.assertEqual(payload["index"]["status"], "governance_missing")
        self.assertEqual(brief.returncode, 0, brief.stderr)
        brief_payload = json.loads(brief.stdout)
        self.assertEqual(brief_payload["status"], "governance_missing")
        self.assertEqual(brief_payload["index"]["status"],
                         "governance_missing")
        self.assertIn("治理目录缺失", brief_payload["message"])
        self.assertNotIn("C:\\\\Users\\\\alice", brief.stdout)
        self.assertEqual(brief_text.returncode, 0, brief_text.stderr)
        self.assertIn("status: governance_missing", brief_text.stdout)
        self.assertFalse((empty / ".governance").exists())

    def test_index_paths_redacted_on_both_surfaces(self):
        fake = types.ModuleType("governance_index")

        def status_index(governance_root, budget_ms=0):
            return {
                "status": "pending_rebuild", "index_exists": True,
                "pending_rebuild": True,
                "index_path": "C:\\Users\\alice\\proj with spaces\\.governance\\.index.sqlite",
                "governance_root": "C:\\Users\\alice\\proj with spaces\\.governance",
                "pending_marker": {
                    "reason": "replace failed C:\\Users\\alice\\proj with spaces\\.governance\\x",
                },
                "error_detail": "C:\\Users\\alice\\proj with spaces\\.governance\\x",
                "capabilities": {"fts5": True, "wal_whitelisted": False,
                                 "sqlite_version": "3.50.4"},
            }

        def forbidden(*args, **kwargs):
            raise AssertionError("index build/refresh must not be called")

        fake.status_index = status_index
        fake.build_index = forbidden
        fake.refresh_index = forbidden
        _make_project(self.root, session=["FEAT-500"], rows=[
            ("P1", "FEAT-500", "当前任务", "🔄 进行中")])
        with mock.patch.dict(sys.modules, {"governance_index": fake}):
            payload = ba._build_payload(
                self.root, ba.resolve_entry.resolve(self.root), 3000,
                "standard", __import__("time").monotonic())
            report = {"state": "ready", "units": [{
                "flow_unit_id": "FEAT-500", "task_id": "FEAT-500",
                "title": "当前任务", "goal": "目标", "acceptance": "验收",
                "runtime_status": "active", "active_loop": True,
                "active_loop_tier": "inner", "loop_count": 0,
                "agent_phase": "act", "fuse_tripped": False,
                "gate_id": "G6", "gate_status": "pending",
                "last_gate_result": None, "last_review": None,
                "return_to": None, "evidence_refs": [], "blockers": [],
                "dependencies": [], "waiting_on": [], "open_children": [],
                "next_action": "继续",
            }]}
            brief = lsb.build_status_brief(
                self.root, report, selected=report["units"][0],
                json_mode=True)
        self.assertEqual(payload["index"]["status"], "pending_rebuild")
        self.assertTrue(payload["index"]["pending_rebuild"])
        self.assertIn("reason", payload["index"])
        self.assertEqual(brief["index"]["status"], "pending_rebuild")
        for text in (json.dumps(payload["index"], ensure_ascii=False),
                     json.dumps(brief["index"], ensure_ascii=False),
                     json.dumps(payload, ensure_ascii=False),
                     json.dumps(brief, ensure_ascii=False),
                     ba.format_text(payload),
                     lsb.format_payload(brief, False)):
            self.assertNotIn("alice", text)
            self.assertNotIn("index_path", text)
            self.assertNotIn("governance_root", text)
        for text in (json.dumps(payload["index"], ensure_ascii=False),
                     json.dumps(brief["index"], ensure_ascii=False),
                     ba.format_text(payload),
                     lsb.format_payload(brief, False)):
            self.assertNotIn(".index.sqlite", text)
            self.assertNotIn("proj with spaces", text)

    def test_corrupt_index_file_is_reported_without_failing(self):
        _make_project(self.root, session=["FEAT-500"], rows=[
            ("P1", "FEAT-500", "当前任务", "🔄 进行中")])
        _write(self.root / ".governance" / ".index.sqlite", "not a database")
        before = _tree_snapshot(self.root)
        bootstrap = _run_cli(
            ["--project-root", str(self.root), "governance-bootstrap",
             "--format", "json"], self.cwd)
        brief = _run_cli(
            ["--project-root", str(self.root), "loop", "status", "--brief",
             "--json"], self.cwd)
        after = _tree_snapshot(self.root)
        self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)
        payload = json.loads(bootstrap.stdout)
        self.assertIn(payload["index"]["status"],
                      ("corrupt", "busy", "unavailable"))
        self.assertTrue(payload["index"]["degraded"])
        self.assertFalse(payload["index"]["index_used_for_data"])
        self.assertNotIn(".index.sqlite", json.dumps(
            payload["index"], ensure_ascii=False))
        self.assertEqual(brief.returncode, 0, brief.stderr)
        brief_payload = json.loads(brief.stdout)
        self.assertIn(brief_payload["index"]["status"],
                      ("corrupt", "busy", "unavailable"))
        self.assertNotIn(".index.sqlite", json.dumps(
            brief_payload["index"], ensure_ascii=False))
        self.assertEqual(before, after)

    def test_index_mapping_windows_paths_sanitized(self):
        raw = {
            "status": "pending_rebuild",
            "index_path": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
            "governance_root": "C:\\Users\\alice\\proj\\.governance",
            "index_exists": True, "pending_rebuild": True,
            "pending_marker": {
                "reason": "replace failed C:\\Users\\alice\\proj\\.governance\\x"},
            "error_detail": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
        }
        mapped = isv.map_index_status(raw)
        self.assertEqual(mapped["status"], "pending_rebuild")
        self.assertNotIn("index_path", mapped)
        self.assertNotIn("governance_root", mapped)
        serialized = json.dumps(mapped, ensure_ascii=False)
        self.assertNotIn("C:\\\\Users", serialized)
        self.assertNotIn("alice", serialized)
        for state in ("missing", "fresh", "stale", "corrupt", "busy",
                      "schema_mismatch", "capability_mismatch",
                      "wal_uncheckpointed", "readonly_unavailable",
                      "governance_missing", "unavailable", "unknown"):
            mapped_state = isv.map_index_status(dict(raw, status=state))
            self.assertEqual(mapped_state["status"], state)
            self.assertEqual(mapped_state["degraded"], state != "fresh")

    def test_windows_newline_text_budget_accounting(self):
        # Simulate Windows CRLF expansion on the rendered body without
        # relying on the host text-mode translation.
        unit = _unit("FEAT-500", goal="目标" * 100, acceptance="验收" * 100,
                     blockers=["阻塞" * 60] * 5)
        _make_project(self.root, units=[unit], rows=[
            ("P1", "FEAT-500", "当前任务", "🔄 进行中")],
            session=["FEAT-500"])
        report = {"state": "ready", "units": [{
            "flow_unit_id": "FEAT-500", "task_id": "FEAT-500",
            "title": "当前任务", "goal": "目标", "acceptance": "验收",
            "runtime_status": "active", "active_loop": True,
            "active_loop_tier": "inner", "loop_count": 0,
            "agent_phase": "act", "fuse_tripped": False, "gate_id": "G6",
            "gate_status": "pending", "last_gate_result": None,
            "last_review": None, "return_to": None, "evidence_refs": [],
            "blockers": ["阻塞" * 60] * 5, "dependencies": [],
            "waiting_on": [], "open_children": [],
            "next_action": "下一步 " * 500,
        }]}
        for json_mode in (False, True):
            payload = lsb.build_status_brief(
                self.root, report, selected=report["units"][0],
                json_mode=json_mode)
            body = lsb.format_payload(payload, json_mode)
            raw = body.encode("utf-8")
            if json_mode:
                crlf = len(raw) + 2
            else:
                crlf = len(raw) + body.count("\n") + 2
            self.assertLessEqual(crlf, lsb.MAX_BRIEF_BYTES)
            self.assertEqual(payload["bytes"], len(raw))
            self.assertLessEqual(len(raw) + 2, 2500)


if __name__ == "__main__":
    unittest.main()
