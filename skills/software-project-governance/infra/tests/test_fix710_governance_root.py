"""FIX-710: a linked worktree's empty or side-effect-only .governance
directory must not shadow the main worktree's governance root.

Every case drives the real shipped hook scripts in disposable repositories.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_SKILL_DIR = _INFRA_DIR.parent
_HOOKS_DIR = _INFRA_DIR / "hooks"
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402


def _find_bash():
    candidates = []
    which = shutil.which("bash")
    if which:
        candidates.append(which)
    for candidate in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ):
        if Path(candidate).is_file():
            candidates.append(candidate)
    probe = "test -d 'C:/'" if sys.platform == "win32" else ":"
    for candidate in candidates:
        try:
            proc = subprocess.run(
                [candidate, "-c", probe], capture_output=True, timeout=10,
                check=False, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return candidate
    return None


_BASH = _find_bash()
_GOV_ROOT_RE = re.compile(r"governance root ([^)]+)\)")

_REVIEW_STUB = """\
import os, sys
with open(os.environ["SPG_TEST_REVIEW_ARGV"], "a", encoding="utf-8") as log:
    log.write(sys.argv[1] + "\\n")
print("M7.4 BLOCKED: stub stop", file=sys.stderr)
sys.exit(2)
"""

_VERIFIER_STUB = """\
import json, os, sys
with open(os.environ["SPG_TEST_HOOK_ARGV"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "governance-write-guard":
    print("Result: PASS")
    sys.exit(0)
print("Governance: N=0 (quick) | 0 passed / 0 failed")
print("[PASS] Check 1")
sys.exit(0)
"""

_EVIDENCE_ROW = (
    "| EVD-9001 | FIX-500 | fixture | 事实依据：fixture | — | "
    "Fixture | 2026-01-01 | G5 | ok |\n"
)


def _fix710_env(base):
    """Hermetic hook environment: no inherited GIT_* / plugin pointers."""
    env = clean_git_env()
    home = base / "home"
    xdg = base / "xdg-cache"
    config = base / "empty-gitconfig"
    home.mkdir(exist_ok=True)
    xdg.mkdir(exist_ok=True)
    config.touch(exist_ok=True)
    env.update(HOME=home.as_posix(), XDG_CACHE_HOME=xdg.as_posix(),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=config.as_posix())
    for key in ("SPG_HOME", "SOFTWARE_PROJECT_GOVERNANCE_HOME"):
        env.pop(key, None)
    # post-commit's quick-check step invokes the literal ``python`` command;
    # provide a shim on hosts (e.g. Ubuntu) that only ship ``python3``.
    if shutil.which("python") is None:
        bin_dir = base / "bin"
        bin_dir.mkdir(exist_ok=True)
        wrapper = bin_dir / "python"
        wrapper.write_text('#!/bin/sh\nexec python3 "$@"\n', encoding="utf-8",
                           newline="\n")
        wrapper.chmod(0o755)
        env["PATH"] = bin_dir.as_posix() + ":" + env.get("PATH", "")
    return env


def _fix710_plugin(base):
    plugin = base / "plugin"
    (plugin / "infra" / "hooks").mkdir(parents=True)
    (plugin / "SKILL.md").write_text("fixture skill\n", encoding="utf-8")
    for name in ("pre-commit", "commit-msg", "post-commit"):
        target = plugin / "infra" / "hooks" / name
        shutil.copyfile(_HOOKS_DIR / name, target)
        target.chmod(0o755)
    (plugin / "infra" / "commit_review.py").write_text(
        _REVIEW_STUB, encoding="utf-8")
    (plugin / "infra" / "verify_workflow.py").write_text(
        _VERIFIER_STUB, encoding="utf-8")
    return plugin


def _diag_root(stderr):
    match = _GOV_ROOT_RE.search(stderr)
    if not match:
        raise AssertionError("linked worktree diagnostic root missing:\n" + stderr)
    return Path(match.group(1)).resolve()


_LEDGER_TEXT = {
    "plan-tracker.md": "| P2 | FIX-500 | fixture | — | 0.1.0 | Fixture | fixture |\n",
    "evidence-log.md": _EVIDENCE_ROW,
    "decision-log.md": "| DEC-1 | 2026-01-01 | Fixture | fixture | fixture |\n",
    "risk-log.md": "| RISK-1 | fixture | Fixture | 2026-01-01 | open |\n",
    "flow-unit-runtime.json": "{}\n",
}
_SIDE_EFFECT_VARIANTS = ("empty", "incidents", "incidents_log", "side_effect_files")


@unittest.skipUnless(_BASH and shutil.which("git"),
                     "requires Git with a functional bash")
class LinkedWorktreeGovernanceRootTests(unittest.TestCase):
    """FIX-710: linked-worktree resolution uses ledger-bearing .governance
    only; empty and tool-side-effect directories fall back to the main root."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix710-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix710_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.plugin = _fix710_plugin(self.base)
        self.main = self.base / "main-repo"
        self.main.mkdir()
        self._git("init", "-q", cwd=self.main)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.main)
        self._git("config", "user.name", "Fixture", cwd=self.main)
        (self.main / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        (self.main / ".governance").mkdir()
        (self.main / ".governance" / "evidence-log.md").write_text(
            _EVIDENCE_ROW, encoding="utf-8")
        (self.main / ".governance" / "plan-tracker.md").write_text(
            _LEDGER_TEXT["plan-tracker.md"], encoding="utf-8")
        (self.main / "file.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".gitignore", "file.txt", cwd=self.main)
        self._git("commit", "-qm", "base", cwd=self.main)
        self.linked = self.base / "linked"
        self._git("worktree", "add", "-q", "-b", "linked-branch",
                  str(self.linked), cwd=self.main)
        hooks_dir = self.main / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for name in ("pre-commit", "commit-msg", "post-commit"):
            shutil.copyfile(_HOOKS_DIR / name, hooks_dir / name)
            (hooks_dir / name).chmod(0o755)
        self._message_count = 0

    def _git(self, *args, cwd):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args], cwd=str(cwd), env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=True, timeout=60).stdout.strip()

    def _run_hook(self, name, args=(), cwd=None, extra_env=None):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [_BASH, (self.main / ".git" / "hooks" / name).as_posix(), *args],
            cwd=str(cwd or self.linked), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)

    def _write_message(self):
        self._message_count += 1
        message = self.base / f"message-{self._message_count}.txt"
        message.write_text("FIX-500: linked fixture\n", encoding="utf-8")
        return message

    def _linked_governance(self, variant):
        gov = self.linked / ".governance"
        if gov.exists():
            shutil.rmtree(gov)
        gov.mkdir(parents=True)
        if variant == "empty":
            return
        if variant == "incidents":
            (gov / "incidents").mkdir()
            return
        if variant == "incidents_log":
            (gov / "incidents").mkdir()
            (gov / "incidents" / "FIX-500.log").write_text(
                "tool log\n", encoding="utf-8")
            return
        if variant == "side_effect_files":
            (gov / ".write-guard-state.json").write_text("{}", encoding="utf-8")
            (gov / "flow-unit-runtime.json.lock").write_text("", encoding="utf-8")
            return
        if variant.startswith("ledger:"):
            name = variant.split(":", 1)[1]
            (gov / name).write_text(_LEDGER_TEXT[name], encoding="utf-8")
            return
        raise AssertionError("unknown governance variant: " + variant)

    def _stage_product_change(self):
        (self.linked / "file.txt").write_text("changed\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)

    def _stage_claude_md(self):
        (self.linked / "CLAUDE.md").write_text("# fixture\n", encoding="utf-8")
        self._git("add", "CLAUDE.md", cwd=self.linked)

    # ── commit-msg ─────────────────────────────────────────────────────────
    def test_commit_msg_side_effect_governance_falls_back_to_main(self):
        self._stage_product_change()
        message = self._write_message()
        for variant in _SIDE_EFFECT_VARIANTS:
            with self.subTest(variant=variant):
                self._linked_governance(variant)
                review_log = self.base / f"review-{variant}.log"
                proc = self._run_hook(
                    "commit-msg", [message.as_posix()],
                    extra_env={"SPG_TEST_REVIEW_ARGV": review_log.as_posix()})
                self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                roots = [Path(line).resolve() for line in
                         review_log.read_text(encoding="utf-8").splitlines()
                         if line]
                self.assertEqual([self.main.resolve()], roots)
                self.assertIn("linked worktree", proc.stderr)
                self.assertEqual(self.main.resolve(), _diag_root(proc.stderr))

    def test_commit_msg_local_ledger_keeps_worktree_root(self):
        self._stage_product_change()
        message = self._write_message()
        for name in _LEDGER_TEXT:
            with self.subTest(ledger=name):
                self._linked_governance("ledger:" + name)
                review_log = self.base / f"review-ledger-{name}.log"
                proc = self._run_hook(
                    "commit-msg", [message.as_posix()],
                    extra_env={"SPG_TEST_REVIEW_ARGV": review_log.as_posix()})
                self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                roots = [Path(line).resolve() for line in
                         review_log.read_text(encoding="utf-8").splitlines()
                         if line]
                self.assertEqual([self.linked.resolve()], roots)
                self.assertNotIn("linked worktree", proc.stderr)

    # ── pre-commit ─────────────────────────────────────────────────────────
    def test_pre_commit_side_effect_governance_falls_back_to_main(self):
        self._stage_claude_md()
        for variant in ("empty", "incidents"):
            with self.subTest(variant=variant):
                self._linked_governance(variant)
                proc = self._run_hook("pre-commit")
                self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
                self.assertIn("BOOTSTRAP DISCIPLINE", proc.stdout)
                self.assertEqual(self.main.resolve(), _diag_root(proc.stderr))

    def test_pre_commit_local_ledger_keeps_worktree_root(self):
        self._stage_claude_md()
        self._linked_governance("ledger:evidence-log.md")
        proc = self._run_hook("pre-commit")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BOOTSTRAP DISCIPLINE", proc.stdout)
        self.assertNotIn("linked worktree", proc.stderr)

    # ── post-commit ────────────────────────────────────────────────────────
    def test_post_commit_side_effect_governance_falls_back_to_main(self):
        for variant in ("empty", "incidents"):
            with self.subTest(variant=variant):
                self._linked_governance(variant)
                (self.linked / "file.txt").write_text(
                    variant + "\n", encoding="utf-8")
                self._git("add", "file.txt", cwd=self.linked)
                self._git("commit", "-qm", "FIX-500: linked " + variant,
                          cwd=self.linked)
                log = self.base / f"hook-argv-{variant}.jsonl"
                proc = self._run_hook(
                    "post-commit",
                    extra_env={"SPG_TEST_HOOK_ARGV": log.as_posix()})
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                self.assertIn(
                    "Commit 'FIX-500' — evidence found in evidence-log",
                    proc.stdout)
                calls = [json.loads(line) for line in
                         log.read_text(encoding="utf-8").splitlines() if line]
                self.assertEqual(
                    ["check-governance", "--scope", "quick", "--project-root"],
                    calls[0][:4])
                self.assertEqual(self.main.resolve(),
                                 Path(calls[0][4]).resolve())
                self.assertEqual(["governance-write-guard", "--project-root"],
                                 calls[1][:2])
                self.assertEqual(self.main.resolve(),
                                 Path(calls[1][2]).resolve())

    def test_post_commit_local_ledger_keeps_worktree_root(self):
        self._linked_governance("ledger:evidence-log.md")
        (self.linked / "file.txt").write_text("local ledger\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)
        self._git("commit", "-qm", "FIX-500: linked local ledger",
                  cwd=self.linked)
        log = self.base / "hook-argv-local.jsonl"
        proc = self._run_hook(
            "post-commit", extra_env={"SPG_TEST_HOOK_ARGV": log.as_posix()})
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("Commit 'FIX-500' — evidence found in evidence-log",
                      proc.stdout)
        calls = [json.loads(line) for line in
                 log.read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual(self.linked.resolve(), Path(calls[0][4]).resolve())
        self.assertEqual(self.linked.resolve(), Path(calls[1][2]).resolve())


@unittest.skipUnless(_BASH and shutil.which("git"),
                     "requires Git with a functional bash")
class NativeLinkedWorktreeCommitTests(unittest.TestCase):
    """FIX-710 acceptance: a side-effect .governance/incidents directory in a
    linked worktree no longer produces the false missing-state block."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix710-native-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix710_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.main = self.base / "main-repo"
        self.main.mkdir()
        self._git("init", "-q", cwd=self.main)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.main)
        self._git("config", "user.name", "Fixture", cwd=self.main)
        (self.main / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        (self.main / "base.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".gitignore", "base.txt", cwd=self.main)
        self._git("commit", "-qm", "base", cwd=self.main)
        hooks_dir = self.main / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for name in ("pre-commit", "commit-msg", "post-commit"):
            shutil.copyfile(_HOOKS_DIR / name, hooks_dir / name)
            (hooks_dir / name).chmod(0o755)
        import loop_workflow
        loop_workflow.start(
            self.main, unit_id="client-work", task="FEAT-901", tier="middle",
            goal="Deliver requested behavior",
            acceptance="A client observes the requested result")
        self.linked = self.base / "linked"
        self._git("worktree", "add", "-q", "-b", "linked-branch",
                  str(self.linked), cwd=self.main)

    def _git(self, *args, cwd):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args], cwd=str(cwd), env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=True, timeout=60).stdout.strip()

    def _run_commit_msg(self, message):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = _SKILL_DIR.as_posix()
        return subprocess.run(
            [_BASH, (self.main / ".git" / "hooks" / "commit-msg").as_posix(),
             message.as_posix()], cwd=str(self.linked), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180, check=False)

    def _prepare_incidents_commit(self):
        (self.linked / ".governance" / "incidents").mkdir(parents=True)
        source = self.linked / "src" / "widget.py"
        source.parent.mkdir(parents=True)
        source.write_text("value = 1\n", encoding="utf-8")
        self._git("add", "src/widget.py", cwd=self.linked)
        message = self.base / "message.txt"
        message.write_text("FEAT-901: deliver reviewed work\n", encoding="utf-8")
        return message

    def test_incidents_only_does_not_report_false_missing_state(self):
        message = self._prepare_incidents_commit()
        proc = self._run_commit_msg(message)
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertIn("M7.4 BLOCKED", combined)
        self.assertNotIn("native work-unit state is missing", combined)
        self.assertIn("no current code-review receipt", combined)

    def test_incidents_only_allows_an_approved_main_governance_review(self):
        from review_record import write_review_record

        message = self._prepare_incidents_commit()
        tree = self._git("write-tree", cwd=self.linked)
        report = self.main / ".governance" / "observation-0.md"
        report.write_text(
            f"Reviewed the staged tree {tree}.\n"
            "**审查结论**: **APPROVED**\n", encoding="utf-8")
        receipt = write_review_record(
            root=self.main, task_id="FEAT-901", round_n=0, result="APPROVED",
            report_path=".governance/observation-0.md",
            reviewer="Code Reviewer", unit_id="client-work", record_only=True,
            bind_tree=tree, require_loop=True)
        self.assertNotIn("error", receipt)
        proc = self._run_commit_msg(message)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("native work-unit state is missing",
                         proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
