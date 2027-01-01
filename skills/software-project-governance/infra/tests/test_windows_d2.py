"""D2 Windows CI slice tests (discovered by test_windows_*.py rule).

Cross-platform runnable; exercises governance-search end-to-end from an
unrelated cwd with Windows-style temp paths, 4096 B stdout bounds, zero
writes, refresh whitelist, Check 44 closeout selector/effective date/traversal
and Python 3.9 parsing for the new D2 modules.

Run:
    python -m unittest test_windows_d2 -v
"""

from __future__ import annotations

import ast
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

import citation_unit as cu  # noqa: E402
import governance_index as gi  # noqa: E402
import governance_search as gs  # noqa: E402
from checks import citation_domain as cd  # noqa: E402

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


def _make_project(root):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    _write(gov / "plan-tracker.md", (
        "# Windows D2 夹具\n\n"
        "| 优先级 | ID | 事项 | 状态 |\n| --- | --- | --- | --- |\n"
        "| P1 | FEAT-121 | 普通工单瘦身 | 进行中 |\n"))
    _write(gov / "evidence-log.md", (
        "# 证据\n\n"
        "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| EVD-2254 | FEAT-121 | 影响分析 | 目标对齐 | 普通工单瘦身正文 refs[governance_id:DEC-396=resolvable] | loc | dev | 2026-11-19 | G11 | 通过 |\n"
        "| EVD-2647 | REL-109 | 治理收尾 | 验证 | 收尾制品正文 | loc | dev | 2027-01-02 | G5 | 备注 |\n"))
    _write(gov / "decision-log.md", (
        "# 决策\n\n"
        "| 编号 | 日期 | 主题 | 决策内容 |\n| --- | --- | --- | --- |\n"
        "| DEC-571 | 2027-01-02 | 发布回执 | 0.103.2 提交后旧发布回执会不会误报？ |\n"))
    _write(gov / "risk-log.md", "# 风险\n")
    _write(gov / "archive" / "decisions" / "decisions-v0.1.0-0.100.0.md", (
        "# 归档\n\n## DEC-396: 常规事务工单\n\n"
        "> | DEC-396 | 2026-11-19 | Coordinator | 正文 0.103.2 提交后必然误报 |\n"))
    _write(gov / "materials" / "DOC-030" / "artifacts" / "obj.json",
           '{"ok": true}\n')
    return gov


def _run_cli(argv, cwd):
    completed = subprocess.run(
        [sys.executable, "-I", str(CLI)] + [str(arg) for arg in argv],
        cwd=str(cwd), capture_output=True, timeout=180, check=False)
    return (
        completed.returncode,
        completed.stdout.decode("utf-8", "replace"),
        completed.stderr.decode("utf-8", "replace"),
        completed.stdout,
    )


class WindowsD2SearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "d2 project with spaces"
        self.gov = _make_project(self.root)
        self.index = self.tmp / "d2 index.sqlite"
        built = gi.build_index(str(self.gov), str(self.index), budget_ms=20000)
        self.assertTrue(built["ok"], built.get("reason"))

    def test_cli_json_text_on_windows_paths_and_stdout_bounds(self):
        unrelated = self.tmp / "unrelated cwd"
        unrelated.mkdir()
        code, stdout, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "FEAT-121",
             "--index", str(self.index), "--format", "json"], unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        payload = json.loads(stdout)
        self.assertEqual(payload["schema"], "governance-search/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertEqual(payload["hits"][0]["id"], "FEAT-121")
        self.assertEqual([row["id"] for row in payload["trace"]["path"]],
                         ["EVD-2254", "DEC-396"])
        self.assertNotIn(str(self.root), stdout)
        self.assertNotIn(str(self.index), stdout)

        code, text, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "EVD-2254",
             "--index", str(self.index), "--format", "text"], unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        self.assertIn("Governance Search governance-search/1", text)
        self.assertNotIn(str(self.root), text)

    def test_rewrite_supplement_and_refresh_whitelist(self):
        payload = gs.build_search_payload(
            str(self.gov), "0.103.2 提交后旧发布回执会不会误报？",
            index_path=str(self.index))
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertTrue(any(hit["id"] == "DEC-571" for hit in payload["hits"]))
        self.assertNotIn("ref", [hit.get("kind") for hit in payload["hits"]])

        scratch = self.tmp / "refresh d2.sqlite"
        refresh = gs.build_search_payload(
            str(self.gov), "EVD-2254", index_path=str(scratch),
            refresh=True, budget_ms=20000)
        self.assertEqual(refresh["index"]["status"], "fresh")
        self.assertTrue(refresh["index"]["refresh"]["attempted"])
        self.assertTrue(refresh["index"]["refresh"]["ok"])
        serialized = json.dumps(refresh, ensure_ascii=False)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn(str(scratch), serialized)
        self.assertNotIn("index_path", refresh["index"]["refresh"])

    def test_default_path_zero_writes_and_missing_governance_exit_semantics(self):
        empty = self.tmp / "empty d2"
        empty.mkdir()
        before = _tree_snapshot(self.root)
        unrelated = self.tmp / "cwd d2"
        unrelated.mkdir()
        code, stdout, stderr, raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "EVD-2254",
             "--format", "json"], unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertLessEqual(len(raw), gs.MAX_STDOUT_BYTES)
        self.assertEqual(json.loads(stdout)["index"]["status"], "missing")
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)
        self.assertFalse((self.gov / ".index.sqlite").exists())

        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(empty), "governance-search", "EVD-2254",
             "--format", "json"], unrelated)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["status"], "governance_missing")

        code, stdout, stderr, _raw = _run_cli(
            ["--project-root", str(self.root), "governance-search", "   ",
             "--format", "json"], unrelated)
        self.assertEqual(code, 2, stderr)
        self.assertEqual(json.loads(stdout)["status"], "invalid_query")


class WindowsD2CitationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "citation project with spaces"
        self.gov = _make_project(self.root)

    def test_closeout_selector_and_effective_date(self):
        result = cd.check_citation_origin(str(self.root))
        # FEAT-152 / D6 (P11): the D2 form asserted posture "warn"; from
        # 2027-01-02 onward Check 44 is FAIL (design §7.5).  Under DEC-713 the
        # 2027-01-02 rows are in the FAIL window but carry no bare record id
        # in their scanned cells, so severity is PASS and issue_count is 0.
        self.assertEqual(result["posture"], "fail")
        self.assertEqual(result["severity"], "PASS")
        # Both 2027-01-02 rows (closeout EVD + DEC-571) are in the FAIL window.
        # P11 (FEAT-154 / D8, 0.105.0; DEC-713): the closeout EVD task column
        # REL-109 is the row's identity, not a citation; the old expectation
        # counted it as a bare id.  The DEC-571 content has no record id and
        # the closeout description/basis/location carry none either -> 0.
        self.assertEqual(result["stats"]["new_rows"], 2)
        self.assertEqual(result["stats"]["violations"], 0)
        self.assertEqual(result["stats"]["warnings"], 0)
        self.assertEqual(result["issue_count"], 0)
        self.assertEqual(result["findings"], [])
        earlier = cd.check_citation_origin(str(self.root),
                                           effective_date="2026-12-31")
        self.assertEqual(earlier["stats"]["new_rows"], 2)
        # With effective date 2027-01-02 both same-day rows are skipped.
        same_day = cd.check_citation_origin(str(self.root),
                                            effective_date="2027-01-02")
        self.assertEqual(same_day["stats"]["new_rows"], 0)
        self.assertEqual(same_day["stats"]["warnings"], 0)
        self.assertEqual(same_day["stats"]["violations"], 0)

    def test_materials_object_and_windows_traversal(self):
        obj = self.gov / "materials" / "DOC-030" / "artifacts" / "obj.json"
        sha = hashlib.sha256(obj.read_bytes()).hexdigest()
        result = cd.check_citation_origin(
            str(self.root), effective_date="2027-01-01")
        self.assertEqual(result["stats"]["new_rows"], 2)
        self.assertEqual(cu.normalize_rel_path("C:\\Windows\\win.ini")[1],
                         "path_rejected")
        self.assertEqual(
            cu.normalize_rel_path("\\\\server\\share\\obj.json")[1],
            "path_rejected")
        ref = {"kind": "object",
               "target": "materials/DOC-030/artifacts/obj.json",
               "path": "materials/DOC-030/artifacts/obj.json",
               "fingerprint": sha}
        ledger = {"by_id": {}, "row_hashes": set()}
        self.assertEqual(
            cu.validate_reference(ref, str(self.gov), ledger), (True, None))
        bad = dict(ref, path="C:\\Windows\\win.ini", target="C:\\Windows\\win.ini")
        self.assertEqual(
            cu.validate_reference(bad, str(self.gov), ledger),
            (False, "path_rejected"))


class Python39SliceTests(unittest.TestCase):
    def test_new_modules_are_python39_parseable(self):
        for name in ("governance_search.py", "citation_unit.py",
                     "checks/citation_domain.py"):
            source = (_INFRA_DIR / name).read_text(encoding="utf-8")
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
                        self.assertNotEqual(keyword.arg, "newline", name)
        for name in ("test_governance_search.py", "test_citation_origin.py",
                     "test_windows_d2.py"):
            path = _HERE / name
            if path.exists():
                ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
