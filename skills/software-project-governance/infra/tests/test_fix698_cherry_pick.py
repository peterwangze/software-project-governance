"""FIX-698: the commit hook accepts a pristine cherry-pick of a reviewed commit.

A clean cherry-pick of a commit whose reviewed tree was APPROVED is allowed
through the original review record (byte-identical patch, no conflict
continuation).  A conflict-resolved cherry-pick still needs an independent
review record bound to the integration staged tree.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

_HERE = Path(__file__).resolve().parent
INFRA = _HERE.parent
for _path in (str(_HERE), str(INFRA)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402
import loop_workflow  # noqa: E402
from review_record import write_review_record  # noqa: E402


class CherryPickReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plugin = INFRA.parent
        self.env = clean_git_env(extra={
            "SOFTWARE_PROJECT_GOVERNANCE_HOME": str(self.plugin)})
        self.git("init", "-q")
        self.git("config", "user.name", "Cherry Pick Verifier")
        self.git("config", "user.email", "cherry@example.invalid")
        self.no_hooks = self.root / "no-hooks"
        self.no_hooks.mkdir()
        self.git("-c", "core.hooksPath=" + str(self.no_hooks),
                 "commit", "--allow-empty", "-m", "initial")
        for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
            target = self.root / ".git" / "hooks" / name
            shutil.copyfile(INFRA / "hooks" / name, target)
            target.chmod(0o755)
        self.main_branch = self.git("branch", "--show-current")
        self.task = "FEAT-901"
        self.unit = "client-work"
        self.stage("src/base.txt", "base\n")
        self.git("-c", "core.hooksPath=" + str(self.no_hooks), "commit", "-m", "base")
        loop_workflow.start(self.root, unit_id=self.unit, task=self.task, tier="middle",
                            goal="Deliver requested behavior",
                            acceptance="A client observes the requested result")

    def git(self, *args, ok=True):
        proc = subprocess.run(["git", "-C", str(self.root), *args], env=self.env,
                              capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(ok, proc.returncode == 0, proc.stdout + proc.stderr)
        return (proc.stdout + proc.stderr).strip()

    def stage(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git("add", "--", name)

    def review(self, tree, rnd=0):
        report = self.root / ".governance" / f"cherry-observation-{rnd}.md"
        report.write_text(f"Examined the cherry-pick candidate tree {tree}.\n"
                          "**审查结论**: **APPROVED**\n", encoding="utf-8")
        receipt = write_review_record(
            root=self.root, task_id=self.task, round_n=rnd, result="APPROVED",
            report_path=report.relative_to(self.root).as_posix(),
            reviewer="Code Reviewer", unit_id=self.unit, record_only=True,
            bind_tree=tree, require_loop=True)
        self.assertNotIn("error", receipt)
        return receipt

    def make_reviewed_commit(self, content):
        self.git("checkout", "-qb", "feature")
        self.stage("src/widget.py", content)
        tree = self.git("write-tree")
        self.review(tree)
        self.git("commit", "-m", f"{self.task}: deliver reviewed work")
        original = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", self.main_branch)
        return original

    def test_clean_cherry_pick_uses_original_review_record(self):
        original = self.make_reviewed_commit("value = 1\n")
        self.stage("src/other.txt", "unrelated integration work\n")
        self.git("-c", "core.hooksPath=" + str(self.no_hooks),
                 "commit", "-m", "integration base")
        self.git("cherry-pick", "--no-commit", original)
        out = self.git("commit", "-C", original)
        self.assertIn("FEAT-901", out)
        self.assertEqual("value = 1\n",
                         (self.root / "src/widget.py").read_text(encoding="utf-8"))
        self.assertEqual("value = 1", self.git("show", "HEAD:src/widget.py"))

    def test_conflict_resolved_cherry_pick_still_requires_integration_record(self):
        original = self.make_reviewed_commit("value = 1\n")
        self.stage("src/widget.py", "value = 9\n")
        self.git("-c", "core.hooksPath=" + str(self.no_hooks),
                 "commit", "-m", "integration base")
        proc = subprocess.run(["git", "-C", str(self.root), "cherry-pick", original],
                              env=self.env, capture_output=True, encoding="utf-8",
                              errors="replace")
        self.assertNotEqual(0, proc.returncode)
        self.stage("src/widget.py", "value = 2\n")
        out = self.git("cherry-pick", "--continue", ok=False)
        self.assertIn("M7.4 BLOCKED", out)
        tree = self.git("write-tree")
        self.review(tree, rnd=1)
        self.git("cherry-pick", "--continue")
        self.assertEqual("value = 2", self.git("show", "HEAD:src/widget.py"))

    def test_conflict_resolution_to_same_tree_still_needs_integration_record(self):
        original = self.make_reviewed_commit("value = 1\n")
        self.stage("src/widget.py", "value = 9\n")
        self.git("-c", "core.hooksPath=" + str(self.no_hooks),
                 "commit", "-m", "integration base")
        proc = subprocess.run(["git", "-C", str(self.root), "cherry-pick", original],
                              env=self.env, capture_output=True, encoding="utf-8",
                              errors="replace")
        self.assertNotEqual(0, proc.returncode)
        self.stage("src/widget.py", "value = 1\n")
        out = self.git("cherry-pick", "--continue", ok=False)
        self.assertIn("M7.4 BLOCKED", out)
        tree = self.git("write-tree")
        self.review(tree, rnd=1)
        self.git("cherry-pick", "--continue")
        self.assertEqual("value = 1", self.git("show", "HEAD:src/widget.py"))

    def test_modified_cherry_pick_patch_is_not_pristine(self):
        original = self.make_reviewed_commit("value = 1\n")
        self.stage("src/other.txt", "unrelated integration work\n")
        self.git("-c", "core.hooksPath=" + str(self.no_hooks),
                 "commit", "-m", "integration base")
        self.git("cherry-pick", "--no-commit", original)
        self.stage("src/widget.py", "value = 2\n")
        out = self.git("commit", "-m", f"{self.task}: deliver reviewed work", ok=False)
        self.assertIn("M7.4 BLOCKED", out)


if __name__ == "__main__":
    unittest.main()
