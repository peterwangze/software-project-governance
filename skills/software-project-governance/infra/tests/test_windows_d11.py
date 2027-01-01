"""FEAT-148 (0.105.0 D11) — Windows slice for external evidence body + cleanup exclusion."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_INFRA = Path(__file__).resolve().parents[1]
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

import evidence_body as eb  # noqa: E402
import governance_store as gs  # noqa: E402
import cleanup as cleanup_mod  # noqa: E402


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _seed(tmp, newline=b"\n"):
    gov = tmp / ".governance"
    long_goal = "目标对齐：Windows 路径外置验证目标段落保持可读，目标对齐段落长度超过三十个字符。"
    row = ("| EVD-1 | FIX-900 | 产品代码 | 旧行 %s | 事实依据：旧行依据 | "
           "某工件 | dev | 2026-08-02 | G11 | ✅ 完成 |"
           % ("占位" * 20))
    header = ("# 当前项目证据记录\n\n| id | task | type | description | "
              "basis | artifacts | actor | date | gate | conclusion |\n")
    _write_bytes(gov / "evidence-log.md",
                 (header + row + "\n").encode("utf-8").replace(b"\n", newline))
    _write_bytes(gov / "plan-tracker.md", b"## plan\n")
    _write_bytes(gov / "agent-locks.json", b'{"active_tasks": {}, "file_locks": {}}\n')
    return gov, long_goal


class WindowsExternalBodyTests(unittest.TestCase):
    def test_externalized_append_preserves_crlf_and_resolves(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov, long_goal = _seed(tmp, newline=b"\r\n")
            basis = "事实依据：" + ("Windows 日志输出 " * 150)
            desc = (long_goal + " 用户影响：获得=自动生效；感知=路径正常；体验变化=否；迁移指南=不需要。" + (" Windows 额外正文说明 " * 80))
            result = gs.evidence_append(
                task_id="FEAT-148", evd_type="验证", description=desc,
                basis=basis, artifacts="docs/reviews/r.md", date="2027-01-01",
                gate="G11", conclusion="✅ 完成", governance_dir=gov,
                repo_root=gov.parent, operation_id="op-" + "a1" * 16)
            self.assertFalse(result.get("error"), result)
            raw = (gov / "evidence-log.md").read_bytes()
            self.assertIn(b"\r\n", raw)
            row = [line for line in raw.decode("utf-8").splitlines()
                   if line.startswith("| EVD-")][-1]
            self.assertLessEqual(len(row.encode("utf-8")),
                                 eb.ROW_THRESHOLD_BYTES)
            pointer = eb.find_pointer(row)
            self.assertIsNotNone(pointer)
            self.assertIn("/", pointer["path"])
            self.assertNotIn("\\", pointer["path"])
            body = eb.read_external_body(gov, pointer)
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["payload"]["description"], desc)

    def test_artifact_path_escape_rejected_on_windows(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                eb.artifact_absolute_path(
                    Path(td) / ".governance", "../../outside.json")
            with self.assertRaises(ValueError):
                eb.artifact_absolute_path(
                    Path(td) / ".governance",
                    "materials/T/artifacts/../../../../../escape.json")

    def test_cleanup_and_backup_helpers_with_backslashes(self):
        self.assertTrue(cleanup_mod._is_evidence_artifact_path(
            ".governance\\materials\\FEAT-148\\artifacts\\op-1.json"))
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            art = gov / "materials" / "FEAT-148" / "artifacts" / "op-1.json"
            _write_bytes(art, b'{"description":"x"}\n')
            _write_bytes(gov / "evidence-log.md", b"# log\n")
            entries = eb.backup_manifest_entries(gov)
            self.assertIn("materials/FEAT-148/artifacts/op-1.json", entries)

    def test_expand_lines_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            art = gov / "materials" / "FEAT-148" / "artifacts" / "op-1.json"
            data = eb.canonical_payload_bytes(
                {"description": "full description body"})
            _write_bytes(art, data)
            row = ("| EVD-2 | FEAT-148 | 验证 | 目标对齐：x 见 "
                   "materials/FEAT-148/artifacts/op-1.json（sha256 %s） | "
                   "事实依据：y | a | dev | 2027-01-01 | G11 | ok |"
                   % eb.sha256_bytes(data))
            proc = subprocess.run(
                [sys.executable, str(_INFRA / "evidence_body.py"),
                 "--expand-lines", "--governance-dir", str(gov)],
                input=row.encode("utf-8"), capture_output=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("full description body",
                          proc.stdout.decode("utf-8"))
            art.unlink()
            proc = subprocess.run(
                [sys.executable, str(_INFRA / "evidence_body.py"),
                 "--expand-lines", "--governance-dir", str(gov)],
                input=row.encode("utf-8"), capture_output=True, timeout=60)
            self.assertEqual(proc.returncode, 3)
            self.assertIn("外置正文缺失", proc.stderr.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
