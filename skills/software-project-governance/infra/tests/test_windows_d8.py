"""FEAT-154 (0.105.0 D8) — Windows slice: path separators, CRLF and CLI.

Runs under the Windows job's automatic ``test_windows_*.py`` discovery and the
Ubuntu 3.9/3.10 explicit entry; all cases are platform-neutral.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA = _HERE.parent
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

import closeout_cleanup as cc  # noqa: E402
from checks import closeout_domain as cd  # noqa: E402

CLI = _INFRA / "verify_workflow.py"
TEST_VERSION = cc.CLOSEOUT_EFFECTIVE_VERSION


def _write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def _write_json(path, payload, newline="\n"):
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _write_bytes(path, text.replace("\n", newline).encode("utf-8"))


def _init_git(root):
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class WindowsPathAndCrlfTests(unittest.TestCase):
    def test_backslash_paths_normalize_and_escape_is_rejected(self):
        self.assertTrue(cc.is_hard_excluded(
            ".governance\\materials\\FEAT-154\\artifacts\\op-1.json"))
        self.assertEqual(
            cc.is_temp_style_path("skills\\pkg\\__pycache__\\x.pyc"),
            "python_bytecode_cache")
        self.assertEqual(cc._normalize_rel(".\\scratch\\temp.txt"),
                         "scratch/temp.txt")
        with tempfile.TemporaryDirectory() as td:
            target, error = cc.safe_join(td, "..\\escape.txt")
            self.assertIsNotNone(error)
            self.assertIsNone(target)
            target, error = cc.safe_join(td, "scratch\\ok.txt")
            self.assertIsNone(error)
            self.assertTrue(target.endswith("ok.txt"))

    def test_apply_with_backslash_register_and_crlf_json(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            _write_bytes(tmp / "scratch" / "temp-a.txt", b"temp\r\n")
            _write_bytes(tmp / "scratch" / "tempdir" / "b.txt", b"b\r\n")
            _write_bytes(gov / "review-REL-999-R0.md", b"review\r\n")
            _write_bytes(gov / ".write-guard-deferred-ledger.jsonl",
                         b'{"hits":0}\r\n')
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": ["scratch\\tempdir"],
                "temp_files": [
                    "scratch\\temp-a.txt",
                    ".governance\\.write-guard-deferred-ledger.jsonl",
                    ".governance\\review-REL-999-R0.md",
                ],
                "work_product_prefixes": [],
            }
            _write_json(task_dir / "closeout-register.json", register,
                        newline="\r\n")
            _init_git(tmp)
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(
                {item["path"] for item in plan["would_delete_temp_files"]},
                {"scratch/temp-a.txt", "scratch/tempdir/b.txt"})
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertFalse((tmp / "scratch" / "temp-a.txt").exists())
            self.assertFalse((tmp / "scratch" / "tempdir").exists())
            self.assertTrue((gov / ".write-guard-deferred-ledger.jsonl").exists())
            self.assertTrue((gov / "review-REL-999-R0.md").exists())

    def test_check46_accepts_backslash_evidence_path_and_crlf_records(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            evidence_rel = ".governance/materials/REL-999/after/e4.json"
            evidence_bytes = b'{"reading":"e4"}\r\n'
            _write_bytes(tmp / evidence_rel, evidence_bytes)
            import hashlib
            sha = hashlib.sha256(evidence_bytes).hexdigest()
            merge_sha = "a" * 40
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": [],
                "work_product_prefixes": [],
                "merge_commit": merge_sha,
            }
            _write_json(task_dir / "closeout-register.json", register,
                        newline="\r\n")
            _write_json(task_dir / "closeout-receipt.json", {
                "schema": "closeout-receipt/1",
                "version": TEST_VERSION,
                "step1_merge": {"pr": 80, "merge_commit": merge_sha},
                "step3_master_sync": {
                    "local_master": merge_sha,
                    "origin_master": merge_sha,
                    "equal": True,
                },
            }, newline="\r\n")
            doc = {
                "schema": "closeout-target-comparison/1",
                "version": TEST_VERSION,
                "readings": [{
                    "target": "目标一", "metric": "E4", "baseline": "0",
                    "reading": "1", "conclusion": "ok",
                    "evidence": [{
                        "path": ".governance\\materials\\REL-999\\after\\e4.json",
                        "sha256": sha,
                    }],
                }],
            }
            _write_bytes(task_dir / ("closeout-%s.md" % TEST_VERSION),
                         ("# closeout\n\n```json\n"
                          + json.dumps(doc, ensure_ascii=False)
                          + "\n```\n").replace("\n", "\r\n").encode("utf-8"))
            plan = cc.build_plan(tmp)
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            checked = cd.check_closeout_consistency(tmp)
            self.assertEqual(checked["applicability"], "applicable")
            self.assertEqual(checked["findings"], [], checked["findings"])
            self.assertEqual(checked["issue_count"], 0)

    def test_cli_dry_run_from_unrelated_cwd_on_windows_path(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as cwd:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            _write_bytes(tmp / "scratch" / "x.txt", b"x\r\n")
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": ["scratch\\x.txt"],
                "work_product_prefixes": [],
            }
            _write_json(task_dir / "closeout-register.json", register)
            _init_git(tmp)
            proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--format", "json"],
                cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["mode"], "dry_run")
            self.assertEqual(
                [item["path"] for item in payload["would_delete_temp_files"]],
                ["scratch/x.txt"])
            self.assertTrue((tmp / "scratch" / "x.txt").exists())


if __name__ == "__main__":
    unittest.main()
