"""D13 Windows CI slice tests (discovered by the test_windows_*.py rule).

Cross-platform runnable; exercises the read-only handoff export and
verification from an unrelated cwd under ``python -I`` on Windows paths with
spaces, CRLF ledger fingerprints, zero-write snapshots, output boundary and
fail-closed exit codes.

Run:
    python -m unittest test_windows_d13 -v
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
CLI = _INFRA_DIR / "verify_workflow.py"


def _write(path, text, newline="\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)


def _make_project(root, *, decision_newline="\n"):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    _write(gov / "plan-tracker.md", """# Windows D13 夹具

## 项目配置

- **项目名称**: Windows 交接夹具
- **项目目标**: 只读导出在 Windows 路径上零写入
- **Profile**: standard
- **工作流版本**: 0.105.0

## 优先级一览

| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |
|--------|----|------|----------|----------|----------|------|
| P1 | FEAT-100 | Windows 活跃单元 | TRIAGE | 0.105.0 | 验收 | 🔄 进行中 |
""")
    _write(gov / "decision-log.md", """# 当前项目决策记录

| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 | 影响范围 | 决策人 | 关联任务 | 后续动作 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DEC-100 | 2026-12-30 | 旧决定 | 背景100 | 决定内容100 | 无 | 原因100 | 范围100 | Coordinator | FEAT-100 | 无 |
| DEC-101 | 2026-12-31 | 新决定 | 背景101 | 决定内容101 | 无 | 原因101 | 范围101 | Coordinator | FEAT-100 | 无 |
""", newline=decision_newline)
    _write(gov / "agent-locks.json", json.dumps({
        "active_tasks": {}, "file_locks": {}}))
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "schema_version": "2.0",
        "workflow_model": "loop-engineering",
        "flow_units": [{
            "flow_unit_id": "FEAT-100",
            "task_id": "FEAT-100",
            "title": "Windows 活跃单元",
            "runtime_status": "active",
            "goal": "目标",
            "acceptance": "验收",
            "root_contract": {
                "unit": "FEAT-100",
                "intent": "Windows 交接意图",
                "acceptance": "验收",
                "authority": "未指定",
                "source": "change-triage/FEAT-100:user-named",
                "criteria": {"acceptance": "验收"},
            },
            "blockers": [],
            "dependencies": [],
            "gate_state": {
                "gate_id": "G6", "status": "pending", "evidence_refs": [],
                "last_result": None,
            },
            "loop_state": {
                "active_loop": True, "active_loop_tier": "inner",
                "agent_phase": "plan", "return_to": [],
                "fuse": {"max_rounds": 5, "tripped": False},
            },
            "gate_history": [],
        }],
    }, ensure_ascii=False, indent=1) + "\n")
    _write(gov / "materials/FEAT-100/review-R0.md",
           "# REVIEW-FEAT-100-R0\n\nAPPROVED\n")
    event = {
        "seq": 1, "prev_hash": "0" * 64, "event_id": "evt-1",
        "kind": "review_recorded", "actor": "review_record",
        "payload": {
            "task_id": "FEAT-100",
            "report_path": ".governance/materials/FEAT-100/review-R0.md",
            "review_id": "REVIEW-FEAT-100-R0",
            "verdict": "APPROVED",
        },
    }
    event["hash"] = hashlib.sha256(json.dumps(
        event, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    _write(gov / "authority-ledger/events.jsonl",
           json.dumps(event, ensure_ascii=False,
                      separators=(",", ":")) + "\n")
    return gov


def _tree_snapshot(root):
    state = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        stat = path.stat()
        if path.is_dir():
            state[rel] = ("dir", None, stat.st_mtime_ns)
        else:
            state[rel] = (
                "file", hashlib.sha256(path.read_bytes()).hexdigest(),
                stat.st_mtime_ns)
    return state


def _run(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    return subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False)


class WindowsD13HandoffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="spg-d13-win-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "handoff project"
        self.root.mkdir(parents=True)
        self.cwd = Path(self._tmp.name) / "unrelated cwd"
        self.cwd.mkdir()
        self.out_dir = Path(self._tmp.name) / "output dir"
        self.out_dir.mkdir()

    def test_export_verify_and_zero_write_with_spaces(self):
        gov = _make_project(self.root)
        before = _tree_snapshot(self.root)
        output = self.out_dir / "handoff package.json"
        export = _run([
            "--project-root", str(self.root), "handoff-export",
            "--recent-decisions", "2", "--output", str(output)], self.cwd)
        self.assertEqual(export.returncode, 0, export.stderr)
        receipt = json.loads(export.stdout)
        self.assertEqual(receipt["schema"], "governance-handoff-write/1")
        self.assertEqual(receipt["status"], "ok")
        package_bytes = output.read_bytes()
        self.assertEqual(
            receipt["file_sha256"],
            hashlib.sha256(package_bytes).hexdigest())
        package = json.loads(package_bytes.decode("utf-8"))
        self.assertEqual(package["schema"], "governance-handoff/1")
        self.assertEqual(package["status"], "ok")
        active_ids = [item["id"]
                      for item in package["active_units"]["items"]]
        self.assertIn("FEAT-100", active_ids)
        self.assertEqual(package["root_contracts"]["items"][0]["intent"],
                         "Windows 交接意图")
        self.assertEqual(len(package["recent_decisions"]["items"]), 2)
        self.assertNotIn(str(self.root), package_bytes.decode("utf-8"))
        self.assertNotIn(str(self.root.resolve()),
                         package_bytes.decode("utf-8"))

        verify = _run([
            "--project-root", str(self.root), "handoff-export",
            "--verify", str(output)], self.cwd)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        report = json.loads(verify.stdout)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["package_file_sha256"],
                         hashlib.sha256(package_bytes).hexdigest())
        self.assertEqual(report["counts"]["records_failed"], 0)
        self.assertEqual(report["counts"]["objects_failed"], 0)

        rejected = _run([
            "--project-root", str(self.root), "handoff-export",
            "--output", str(gov / "inside.json")], self.cwd)
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(
            json.loads(rejected.stdout)["status"], "output_path_rejected")
        self.assertFalse((gov / "inside.json").exists())
        self.assertEqual(before, _tree_snapshot(self.root))
        self.assertFalse((gov / ".index.sqlite").exists())
        self.assertFalse((gov / ".index.lock").exists())

    def test_crlf_ledger_fingerprint_and_tamper_exit_2(self):
        gov = _make_project(self.root, decision_newline="\r\n")
        output = self.out_dir / "crlf-package.json"
        export = _run([
            "--project-root", str(self.root), "handoff-export",
            "--output", str(output)], self.cwd)
        self.assertEqual(export.returncode, 0, export.stderr)
        package = json.loads(output.read_text(encoding="utf-8"))
        raw = (gov / "decision-log.md").read_bytes().decode("utf-8")
        dec101 = next(line for line in raw.replace("\r\n", "\n").split("\n")
                      if line.startswith("| DEC-101 |"))
        expected = hashlib.sha256(dec101.encode("utf-8")).hexdigest()
        item = [entry for entry in package["recent_decisions"]["items"]
                if entry["id"] == "DEC-101"][0]
        self.assertEqual(item["line_text_sha256"], expected)

        ok = _run([
            "--project-root", str(self.root), "handoff-export",
            "--verify", str(output)], self.cwd)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        text = (gov / "decision-log.md").read_bytes().decode("utf-8")
        _write(gov / "decision-log.md",
               text.replace("决定内容101", "决定内容101-改"),
               newline="\r\n")
        bad = _run([
            "--project-root", str(self.root), "handoff-export",
            "--verify", str(output)], self.cwd)
        self.assertEqual(bad.returncode, 2)
        report = json.loads(bad.stdout)
        self.assertEqual(report["status"], "mismatch")
        reasons = {(entry.get("key"), entry.get("reason"))
                   for entry in report["mismatches"]}
        self.assertIn(("DEC-101", "row_sha256_mismatch"), reasons)

    def test_stdout_export_missing_governance_and_invalid_package(self):
        _make_project(self.root)
        stdout = _run([
            "--project-root", str(self.root), "handoff-export"], self.cwd)
        self.assertEqual(stdout.returncode, 0, stdout.stderr)
        payload = json.loads(stdout.stdout)
        self.assertEqual(payload["schema"], "governance-handoff/1")
        self.assertEqual(payload["status"], "ok")
        self.assertNotIn(str(self.root), stdout.stdout)

        empty = Path(self._tmp.name) / "empty project"
        empty.mkdir()
        missing = _run([
            "--project-root", str(empty), "handoff-export"], self.cwd)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        missing_payload = json.loads(missing.stdout)
        self.assertEqual(missing_payload["status"], "governance_missing")
        self.assertIn("只读导出包", missing_payload["remedy"])

        broken = self.out_dir / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        invalid = _run([
            "--project-root", str(self.root), "handoff-export",
            "--verify", str(broken)], self.cwd)
        self.assertEqual(invalid.returncode, 2)
        self.assertEqual(
            json.loads(invalid.stdout)["status"], "invalid_package")

    def test_text_format_on_windows(self):
        _make_project(self.root)
        proc = _run([
            "--project-root", str(self.root), "handoff-export",
            "--format", "text"], self.cwd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Governance Handoff Export", proc.stdout)
        self.assertIn("active_units:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
