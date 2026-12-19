"""FIX-712: Step 12 separates free-text path mentions from dedicated
reference-field declarations and renders one honest banner per cause.

Acceptance readings (plan-tracker FIX-712):
1. a docs/reviews, .governance/incidents or .governance/reports path string
   that exists only in a command summary / free text never blocks;
2. a dedicated reference field that declares an unreadable in-repo file
   still blocks, and the banner names the cause, the path and the row id;
3. tool fault, speculation wording and fabrication wording each render
   their own banner text;
4. existing evidence-row reading (task filtering, negation handling, the
   source-verified corpus read) is unchanged.

Every case drives the REAL shipped commit-msg hook in a temp repository
(no commits are made in the task worktree)."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_hooks import _BASH, _BASH_PYTHON, _fix658_env, _fix658_plugin  # noqa: E402

_REF_BANNER = "证据引用的文件读不到"
_SPECULATION_BANNER = "ungrounded speculation language"
_FABRICATION_BANNER = "fabrication wording"
_TOOL_BANNER = "TOOL FAILURE"


def _row(evd, task, *, basis, artifacts="—", description=None):
    """One canonical 10-column evidence row (governance_store writer shape:
    id | task_ref | type | description | basis | artifacts | actor | date |
    gate | conclusion)."""
    if description is None:
        description = "目标对齐：FIX-712 证据行引用字段判定用例，长度满足说明要求。"
    return ("| {evd} | {task} | 实施开发 | {description} | "
            "事实依据：{basis} | {artifacts} | dev | 2026-12-19 | G5 | ok |"
            ).format(evd=evd, task=task, description=description,
                     basis=basis, artifacts=artifacts)


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class FactGroundingReferenceFieldTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix712-hook-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix658_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.repo = self.base / "repo"
        (self.repo / ".governance").mkdir(parents=True)
        (self.repo / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        self.plugin = _fix658_plugin(self.base)
        # The gate under test is Step 12; the work-unit receipt checker and
        # the Step-13 migration helper are not part of this contract.
        (self.plugin / "infra" / "commit_review.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        (self.plugin / "infra" / "user_impact_check.py").write_text(
            "import sys\nsys.stdout.write('STATUS\\tALLOW\\n')\nsys.exit(0)\n",
            encoding="utf-8")
        self._git("init", "-q")
        self._git("config", "user.email", "fixture@example.invalid")
        self._git("config", "user.name", "Fixture")
        (self.repo / "file.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".gitignore", "file.txt")
        self._git("commit", "-qm", "base")
        (self.repo / "file.txt").write_text("staged\n", encoding="utf-8")
        self._git("add", "file.txt")
        self.message = self.base / "message.txt"
        self.message.write_text("FIX-712: fixture\n", encoding="utf-8")

    def _git(self, *args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args],
            cwd=str(self.repo), env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=True,
            timeout=60).stdout.strip()

    def _write_ledger(self, rows):
        (self.repo / ".governance" / "evidence-log.md").write_text(
            "\n".join(rows) + "\n", encoding="utf-8")

    def _write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _run(self, extra_env=None):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [_BASH,
             (self.plugin / "infra" / "hooks" / "commit-msg").as_posix(),
             self.message.as_posix()],
            cwd=str(self.repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)

    def _assert_pass(self, proc):
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("FACT GROUNDING BLOCKED", proc.stdout)

    def _assert_blocked(self, proc):
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    # ── reading 1: free-text path strings are not declarations ─────────────
    def test_free_text_command_summary_paths_never_block(self):
        for path in ("docs/reviews/retired-review.md",
                     ".governance/incidents/FIX-712-retired.md",
                     ".governance/reports/retired-report.md"):
            with self.subTest(path=path):
                record = {"command": "grep -n '{0}' out.txt".format(path),
                          "observed": "matched line"}
                self._write_ledger([
                    _row("EVD-9501", "FIX-712",
                         basis=json.dumps(record, ensure_ascii=False))])
                proc = self._run()
                self._assert_pass(proc)
                # the skip is disclosed on stderr, never as a fault
                self.assertIn("FACT GROUNDING: note:", proc.stderr)
                self.assertIn(path, proc.stderr)

    # ── reading 2: the dedicated reference field still blocks ──────────────
    def test_declared_reference_missing_file_blocks_with_ref_banner(self):
        missing = "docs/reviews/retired-review.md"
        # The declaration is verified with and without a structured fact:
        # the dedicated field is a claim on its own.
        for basis in (json.dumps({"command": "true"}, ensure_ascii=False),
                      "命令输出已核对"):
            with self.subTest(basis=basis):
                self._write_ledger([
                    _row("EVD-9502", "FIX-712", basis=basis,
                         artifacts=missing)])
                proc = self._run()
                self._assert_blocked(proc)
                self.assertIn(_REF_BANNER, proc.stdout)
                self.assertIn(missing, proc.stdout)
                self.assertIn("EVD-9502", proc.stdout)
                # remedy is named; the banner is not the speculation one
                self.assertIn("更正证据行", proc.stdout)
                self.assertNotIn(_SPECULATION_BANNER, proc.stdout)
                self.assertNotIn(_FABRICATION_BANNER, proc.stdout)

    # ── reading 3: one honest banner per cause ─────────────────────────────
    def _broken_engine_bin(self):
        """A python3 shim that answers the discovery probe but dies on the
        FIX-445 engine's embedded code (a helper that cannot run)."""
        real = shutil.which("python3") or shutil.which("python")
        self.assertIsNotNone(real, "no real python interpreter to delegate to")
        fake = self.base / "broken-engine-bin"
        fake.mkdir()
        stub = fake / "python3"
        stub.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-c" ] && [ "$2" = "import sys" ]; then exit 0; fi\n'
            'case "$2" in\n'
            "  *FIX445_ENGINE_RC*) exit 9;;\n"
            "esac\n"
            'exec "{0}" "$@"\n'.format(real),
            encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        return fake.as_posix() + ":" + self.env["PATH"]

    def test_engine_tool_fault_renders_the_tool_fault_banner(self):
        self._write_ledger([
            _row("EVD-9503", "FIX-712",
                 basis=json.dumps({"command": "true"}, ensure_ascii=False))])
        proc = self._run(extra_env={"PATH": self._broken_engine_bin()})
        self._assert_blocked(proc)
        self.assertIn(_TOOL_BANNER, proc.stdout)
        self.assertIn("Fault class:", proc.stdout)
        self.assertIn("engine-exit", proc.stdout)
        # a tool fault is never rendered as an evidence claim about wording
        self.assertNotIn(_SPECULATION_BANNER, proc.stdout)
        self.assertNotIn(_FABRICATION_BANNER, proc.stdout)

    def test_speculation_wording_renders_the_speculation_banner(self):
        self._write_ledger([
            _row("EVD-9504", "FIX-712", basis="我猜测这项改动已经完成")])
        proc = self._run()
        self._assert_blocked(proc)
        self.assertIn(_SPECULATION_BANNER, proc.stdout)
        self.assertNotIn(_TOOL_BANNER, proc.stdout)
        self.assertNotIn(_FABRICATION_BANNER, proc.stdout)

    def test_fabrication_wording_renders_the_fabrication_banner(self):
        self._write_ledger([
            _row("EVD-9505", "FIX-712", basis="我编造了测试结果")])
        proc = self._run()
        self._assert_blocked(proc)
        self.assertIn(_FABRICATION_BANNER, proc.stdout)
        self.assertIn("编造", proc.stdout)
        self.assertNotIn(_SPECULATION_BANNER, proc.stdout)
        self.assertNotIn(_TOOL_BANNER, proc.stdout)

    # ── reading 4: existing evidence-row reading is unchanged ──────────────
    def test_other_tasks_rows_are_not_read_for_this_task(self):
        self._write_ledger([
            _row("EVD-9506", "FIX-999",
                 basis="命令输出已核对",
                 artifacts="docs/reviews/missing-for-another-task.md"),
            _row("EVD-9507", "FIX-712", basis="命令输出已核对")])
        self._assert_pass(self._run())

    def test_negated_safety_statement_still_passes(self):
        self._write_ledger([
            _row("EVD-9508", "FIX-712",
                 basis="时间戳取自命令回显，不编造时戳。")])
        self._assert_pass(self._run())

    def test_existing_declared_corpus_file_is_still_read_and_used(self):
        # The declared artifact still feeds the source-verified citation
        # engine (FIX-445 read path unchanged): the verdict span is exempt
        # only because the row record whole-value equals the artifact's.
        record = {"id": "FIX-712-R1", "command": "bash check.sh",
                  "utc_start": "2026-12-19T10:00:00.0000000Z",
                  "utc_end": "2026-12-19T10:00:01.0000000Z",
                  "observed": "PASS｜我编造了测试结果"}
        self._write("docs/reviews/FIX-712-records.json",
                    json.dumps([record], ensure_ascii=False, indent=1))
        self._write_ledger([
            _row("EVD-9509", "FIX-712",
                 basis=json.dumps(record, ensure_ascii=False),
                 artifacts="docs/reviews/FIX-712-records.json")])
        self._assert_pass(self._run())


if __name__ == "__main__":
    unittest.main()
