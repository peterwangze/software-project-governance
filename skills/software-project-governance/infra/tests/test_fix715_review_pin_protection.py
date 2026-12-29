"""FIX-715 — review snapshot-tree pins survive gc, honest missing-tree verdicts,
and closed-unit historical reads disclose instead of blocking."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import bootstrap_aggregate as ba  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import checks.loop_receipts as loop_receipts  # noqa: E402
import governance_readers  # noqa: E402
import loop_workflow  # noqa: E402
import review_record  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402

_ACTIVE_VERSION = read_active_version() or "0.0.0"

_REAL_GIT = shutil.which("git") or "git"
_WRAPPER_SOURCE = r'''import json, os, subprocess, sys
log_path, real_git, mode = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
stdin_data = None
if any(arg.startswith("--batch-check") for arg in args):
    stdin_data = sys.stdin.buffer.read()
with open(log_path, "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "no_lazy_flag": "--no-lazy-fetch" in args,
                          "env_no_lazy": os.environ.get("GIT_NO_LAZY_FETCH"),
                          "input": stdin_data.decode("ascii", "replace") if stdin_data is not None else None}) + "\n")
if mode == "reject_no_lazy" and "--no-lazy-fetch" in args:
    sys.stderr.write("unknown option: --no-lazy-fetch\n"
                     "usage: git [-v | --version] [-h | --help] [-C <path>] [-c <name>=<value>]\n"
                     "           [--exec-path[=<path>]] [--html-path] [--man-path] [--info-path]\n"
                     "           [-p | --paginate | -P | --no-pager] [--no-replace-objects] [--bare]\n"
                     "           [--git-dir=<path>] [--work-tree=<path>] [--namespace=<name>]\n"
                     "           [--config-env=<name>=<envvar>] <command> [<args>]\n")
    sys.exit(129)
if mode == "fail_update_ref" and "update-ref" in args:
    sys.stderr.write("fatal: simulated update-ref failure\n")
    sys.exit(128)
if mode == "config_error" and "config" in args:
    sys.stderr.write("fatal: simulated config failure\n")
    sys.exit(128)
if mode == "bad_version" and "--no-lazy-fetch" in args and "version" in args:
    sys.stdout.write("git version 2.45.0 extra\n")
    sys.exit(0)
if mode == "stderr_version" and "--no-lazy-fetch" in args and "version" in args:
    sys.stdout.write("git version 2.45.0\n")
    sys.stderr.write("warning: simulated version diagnostic\n")
    sys.exit(0)
if mode == "version_fail" and "--no-lazy-fetch" in args and "version" in args:
    sys.stderr.write("fatal: simulated version failure\n")
    sys.exit(128)
if mode == "old_version" and "version" in args:
    sys.stdout.write("git version 1.9.9\n")
    sys.exit(0)
if mode in ("unix_version", "windows_version", "apple_version") and "--no-lazy-fetch" in args and "version" in args:
    sys.stdout.write({
        "unix_version": "git version 2.43.0\n",
        "windows_version": "git version 2.52.0.windows.1\n",
        "apple_version": "git version 2.39.5 (Apple Git-154)\n",
    }[mode])
    sys.exit(0)
# normal/capable are flag-observation substitutes only: they strip the flag
# before delegating, so they verify caller behavior, not old-Git prevention.
# reject_no_lazy models an old Git rejecting the option (exit 129 + diagnostic);
# observe forwards every argument unchanged to the real Git for capability
# branching on the actual host. unix_version/windows_version simulate only the
# version probe; after logging the caller's complete arguments they strip that
# simulated-capability flag before forwarding a real local object query, so the
# test model stays valid on hosts whose real Git does not know the flag.
if mode in ("normal", "capable") and "--no-lazy-fetch" in args:
    if "version" in args:
        sys.stdout.write("git version 2.45.0\n")
        sys.exit(0)
    args = [arg for arg in args if arg != "--no-lazy-fetch"]
if mode in ("unix_version", "windows_version") and "--no-lazy-fetch" in args:
    args = [arg for arg in args if arg != "--no-lazy-fetch"]
completed = subprocess.run([real_git, *args], input=stdin_data)
sys.exit(completed.returncode)
'''


def _git(root, *args, check=True):
    result = subprocess.run([_REAL_GIT, "-C", str(root), *args],
                            env=clean_git_env(), capture_output=True, text=True)
    if check and result.returncode:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result


def _make_repo(root, *, object_format=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    command = [_REAL_GIT, "init", "--quiet"]
    if object_format:
        command.append("--object-format=" + object_format)
    command.append(str(root))
    result = subprocess.run(command, env=clean_git_env(), capture_output=True, text=True)
    if result.returncode:
        return False, result.stderr
    hooks = root / ".fixture-hooks"
    hooks.mkdir(exist_ok=True)
    for key, value in (("core.hooksPath", str(hooks)), ("user.name", "Fixture"),
                       ("user.email", "fixture@example.invalid"), ("commit.gpgsign", "false")):
        _git(root, "config", key, value)
    (root / ".gitignore").write_text(".governance/\nreport*.md\nreview-*.md\n", encoding="utf-8")
    (root / "subject.txt").write_text("base\n", encoding="utf-8")
    _git(root, "add", ".gitignore", "subject.txt")
    _git(root, "commit", "-qm", "base")
    return True, ""


def _uncommitted_tree(root, name, content):
    root = Path(root)
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", "--", name)
    tree = _git(root, "write-tree").stdout.strip()
    _git(root, "rm", "--cached", "-q", "--", name)
    return tree


def _write_report(root, name, tree, verdict="APPROVED"):
    (Path(root) / name).write_text(
        f"Reviewed tree {tree}.\n**审查结论**: **{verdict}**\n", encoding="utf-8")


def _record(root, tree, *, task="FIX-715", round_n=0, result="NEEDS_CHANGE",
            report_name="report.md", reviewer="Reviewer", **kwargs):
    _write_report(root, report_name, tree, result)
    return review_record.write_review_record(
        task_id=task, round_n=round_n, result=result, report_path=report_name,
        reviewer=reviewer, root=root, bind_tree=tree, record_only=True, **kwargs)


def _delete_loose_object(root, oid):
    path = Path(root) / ".git" / "objects" / oid[:2] / oid[2:]
    if path.exists():
        os.chmod(path, 0o644)
        path.unlink()
        return True
    return False


def _install_fake_git(bin_dir, log_path, mode):
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper = bin_dir / "git_wrapper.py"
    wrapper.write_text(_WRAPPER_SOURCE, encoding="utf-8")
    if os.name == "nt":
        launcher = bin_dir / "git.cmd"
        launcher.write_text(
            f'@echo off\r\n"{sys.executable}" "{wrapper}" "{log_path}" "{_REAL_GIT}" "{mode}" %*\r\n',
            encoding="ascii")
    else:
        launcher = bin_dir / "git"
        launcher.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{wrapper}" "{log_path}" "{_REAL_GIT}" "{mode}" "$@"\n',
            encoding="utf-8")
        launcher.chmod(0o755)
    return bin_dir


def _entry_mentions(entry, needle):
    """True when a wrapper log entry mentions needle in argv or stdin."""
    args = entry.get("args") or ()
    return any(needle in str(arg) for arg in args) or needle in (entry.get("input") or "")


class _RepoCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        ok, error = _make_repo(self.root)
        self.assertTrue(ok, error)
        self._old_path = os.environ.get("PATH")
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self._old_path))
        self.addCleanup(review_record._reset_git_capability_cache)

    def git(self, *args, check=True):
        return _git(self.root, *args, check=check)

    def use_fake_git(self, mode="normal"):
        folder = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(shutil.rmtree, folder, True)
        log_path = folder / "git.log"
        bin_dir = _install_fake_git(folder / "bin", log_path, mode)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + (self._old_path or "")
        review_record._reset_git_capability_cache()
        return log_path

    @staticmethod
    def log_entries(log_path):
        if not Path(log_path).exists():
            return []
        return [json.loads(line) for line in Path(log_path).read_text(encoding="utf-8").splitlines()
                if line.strip()]


class PinGcTests(_RepoCase):
    def test_real_registration_protects_tree_across_gc(self):
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed bytes\n")
        control = _uncommitted_tree(self.root, "control.txt", "control bytes\n")
        head_before = self.git("rev-parse", "HEAD").stdout.strip()
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "protected")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "--prune=now")
        self.assertEqual(self.git("cat-file", "-t", tree).stdout.strip(), "tree")
        blob = self.git("rev-parse", f"{tree}:staged.txt").stdout.strip()
        self.assertEqual(self.git("cat-file", "-t", blob).stdout.strip(), "blob")
        self.assertNotEqual(self.git("cat-file", "-e", control, check=False).returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.strip(), head_before)
        ref = f"refs/governance/review-trees/tree-{tree}"
        self.assertEqual(self.git("rev-parse", ref).stdout.strip(), tree)


class ReferenceShapeTests(_RepoCase):
    def test_two_records_same_tree_share_one_tree_ref(self):
        tree = _uncommitted_tree(self.root, "one.txt", "one\n")
        self.assertNotIn("error", _record(self.root, tree, task="FIX-715", round_n=0))
        self.assertNotIn("error", _record(self.root, tree, task="FIX-716", round_n=0))
        refs = [line.split()[0] for line in self.git(
            "for-each-ref", "--format=%(refname)", "refs/governance/review-trees/").stdout.splitlines()]
        self.assertEqual(refs, [f"refs/governance/review-trees/tree-{tree}"])

    def test_two_worktrees_same_record_name_keep_both_trees(self):
        workspace = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(shutil.rmtree, workspace, True)
        trees = []
        for name in ("a", "b"):
            worktree = workspace / name
            self.git("worktree", "add", "--detach", "--quiet", str(worktree), "HEAD")
            (worktree / ".governance").mkdir(exist_ok=True)
            tree = _uncommitted_tree(worktree, f"{name}.txt", name + "\n")
            summary = _record(worktree, tree)
            self.assertNotIn("error", summary, summary)
            self.assertEqual(Path(summary["review_file"]).name, "review-FIX-715-R0.md")
            trees.append(tree)
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)",
                        "refs/governance/review-trees/").stdout.splitlines()
        targets = dict(line.split() for line in refs)
        for tree in trees:
            self.assertEqual(targets[f"refs/governance/review-trees/tree-{tree}"], tree)

    def test_force_backup_tree_gets_ref(self):
        tree_a = _uncommitted_tree(self.root, "a.txt", "a\n")
        tree_b = _uncommitted_tree(self.root, "b.txt", "b\n")
        first = _record(self.root, tree_a, task="FIX-715", round_n=0, reviewer="Reviewer")
        self.assertNotIn("error", first, first)
        second = _record(self.root, tree_b, task="FIX-715", round_n=0, reviewer="Reviewer",
                         force=True)
        self.assertNotIn("error", second, second)
        self.assertTrue(second.get("force_overwrite"))
        self.assertTrue(Path(second["previous_record_backup"]).is_file())
        self.assertEqual(second["pin_protection"]["result"], "protected")
        self.assertEqual(second["pin_protection"]["backup"]["result"], "protected")
        for tree in (tree_a, tree_b):
            ref = f"refs/governance/review-trees/tree-{tree}"
            self.assertEqual(self.git("rev-parse", ref).stdout.strip(), tree)

    def test_symbolic_protection_ref_is_not_written(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        target_tree = _uncommitted_tree(self.root, "b.txt", "b\n")
        self.git("update-ref", "refs/governance/review-trees/review-target", target_tree)
        self.git("symbolic-ref", f"refs/governance/review-trees/tree-{tree}",
                 "refs/governance/review-trees/review-target")
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "unavailable")
        self.assertIn("symbolic", summary["pin_protection"]["detail"])
        self.assertEqual(
            self.git("symbolic-ref", f"refs/governance/review-trees/tree-{tree}").stdout.strip(),
            "refs/governance/review-trees/review-target")
        self.assertEqual(
            self.git("rev-parse", "refs/governance/review-trees/review-target").stdout.strip(),
            target_tree)

    def test_existing_ref_to_another_tree_is_not_moved(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        other = _uncommitted_tree(self.root, "b.txt", "b\n")
        ref = f"refs/governance/review-trees/tree-{tree}"
        self.git("update-ref", ref, other)
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "unavailable")
        self.assertEqual(self.git("rev-parse", ref).stdout.strip(), other)

    def test_existing_record_name_ref_counts_as_protected_and_protect_is_noop(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        gov = self.root / ".governance"
        gov.mkdir(exist_ok=True)
        (gov / "review-FIX-715-R0.md").write_text(
            "# Review Record (machine-written by review-record)\n\n"
            f"- snapshot_tree: {tree}\n", encoding="utf-8")
        old_ref = "refs/governance/review-trees/review-FIX-715-R0"
        self.git("update-ref", old_ref, tree)
        inventory = review_record.review_pin_inventory(self.root)
        self.assertTrue(inventory["complete"])
        self.assertEqual((inventory["tree_pins"], inventory["present"],
                          inventory["protected"], inventory["unprotected"],
                          inventory["missing"]), (1, 1, 1, 0, 0))
        result = review_record.protect_review_pins(self.root)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["remaining_unprotected"], 0)
        self.assertEqual(self.git("rev-parse", old_ref).stdout.strip(), tree)
        refs = self.git("for-each-ref", "--format=%(refname)",
                        "refs/governance/review-trees/").stdout.splitlines()
        self.assertEqual(refs, [old_ref])

    def test_sha256_repository_first_creation_idempotent_and_gc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, error = _make_repo(root, object_format="sha256")
            if not ok:
                self.skipTest("git does not support --object-format=sha256: " + error)
            tree = _uncommitted_tree(root, "sha.txt", "sha bytes\n")
            self.assertEqual(len(tree), 64)
            first = _record(root, tree)
            self.assertNotIn("error", first, first)
            self.assertEqual(first["pin_protection"]["result"], "protected")
            second = _record(root, tree, round_n=1)
            self.assertNotIn("error", second, second)
            self.assertEqual(second["pin_protection"]["result"], "protected")
            ref = f"refs/governance/review-trees/tree-{tree}"
            self.assertEqual(_git(root, "rev-parse", ref).stdout.strip(), tree)
            _git(root, "reflog", "expire", "--expire=now", "--all")
            _git(root, "gc", "--prune=now")
            self.assertEqual(_git(root, "cat-file", "-t", tree).stdout.strip(), "tree")
            blob = _git(root, "rev-parse", f"{tree}:sha.txt").stdout.strip()
            self.assertEqual(_git(root, "cat-file", "-t", blob).stdout.strip(), "blob")

    def test_update_ref_command_uses_no_deref_and_zero_old_value(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        log_path = self.use_fake_git("normal")
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        entries = [entry for entry in self.log_entries(log_path)
                   if "update-ref" in entry["args"]]
        self.assertTrue(entries, self.log_entries(log_path))
        args = entries[0]["args"]
        self.assertIn("--no-deref", args)
        self.assertIn(f"refs/governance/review-trees/tree-{tree}", args)
        self.assertIn(tree, args)
        self.assertIn("0" * len(tree), args)


    def test_force_backup_creates_ref_for_unprotected_old_tree(self):
        tree_a = _uncommitted_tree(self.root, "a.txt", "a\n")
        tree_b = _uncommitted_tree(self.root, "b.txt", "b\n")
        self.assertNotIn("error", _record(self.root, tree_a))
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree_a}")
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)",
                                  "refs/governance/review-trees/").stdout.strip(), "")
        summary = _record(self.root, tree_b, force=True)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["backup"]["result"], "protected")
        for tree in (tree_a, tree_b):
            self.assertEqual(self.git("rev-parse", f"refs/governance/review-trees/tree-{tree}").stdout.strip(), tree)

    def test_concurrent_same_tree_creation_after_cas_failure_is_protected(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        gov = self.root / ".governance"
        gov.mkdir(exist_ok=True)
        (gov / "review-FIX-715-R0.md").write_text(
            "# Review Record (machine-written by review-record)\n\n"
            f"- snapshot_tree: {tree}\n", encoding="utf-8")
        ref = f"refs/governance/review-trees/tree-{tree}"
        real = review_record._git_capture
        state = {"raced": False}

        def racy(root, *args, **kwargs):
            if args and args[0] == "update-ref" and ref in args and not state["raced"]:
                state["raced"] = True
                _git(root, "update-ref", "--no-deref", ref, tree, "0" * len(tree))
                return {"returncode": 128, "stdout": b"", "stderr": b"fatal: simulated CAS failure\n"}
            return real(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=racy):
            result = review_record.protect_review_pins(self.root)
        self.assertTrue(state["raced"])
        self.assertEqual((result["created"], result["kept"], result["failed"],
                          result["remaining_unprotected"], result["complete"]),
                         (0, 1, [], 0, True))
        self.assertEqual(self.git("rev-parse", ref).stdout.strip(), tree)


class ProtectionFailureTests(_RepoCase):
    def test_ref_store_failure_discloses_and_protect_recovers(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        blocker = self.root / ".git" / "refs" / "governance" / "review-trees"
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("blocked", encoding="utf-8")
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "unavailable")
        self.assertTrue(Path(summary["review_file"]).is_file())
        blocker.unlink()
        result = review_record.protect_review_pins(self.root)
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["remaining_unprotected"], 0)
        ref = f"refs/governance/review-trees/tree-{tree}"
        self.assertEqual(self.git("rev-parse", ref).stdout.strip(), tree)

    def test_protection_command_failure_is_disclosure_not_registration_failure(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        self.use_fake_git("fail_update_ref")
        summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "unavailable")
        self.assertTrue(Path(summary["review_file"]).is_file())

    def test_git_unavailable_during_protection_discloses(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        with mock.patch.object(review_record, "_git_capture", return_value=None):
            summary = _record(self.root, tree)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "unavailable")
        result = review_record.protect_review_pins(self.root)
        self.assertEqual(result["created"], 1)

    def test_full_clone_backup_protection_without_no_lazy_fetch_support(self):
        tree_a = _uncommitted_tree(self.root, "a.txt", "a\n")
        tree_b = _uncommitted_tree(self.root, "b.txt", "b\n")
        self.assertNotIn("error", _record(self.root, tree_a))
        log_path = self.use_fake_git("reject_no_lazy")
        Path(log_path).unlink(missing_ok=True)
        summary = _record(self.root, tree_b, force=True)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "protected")
        self.assertEqual(summary["pin_protection"]["backup"]["result"], "protected")
        for tree in (tree_a, tree_b):
            ref = f"refs/governance/review-trees/tree-{tree}"
            self.assertEqual(self.git("rev-parse", ref).stdout.strip(), tree)
        entries = self.log_entries(log_path)
        self.assertFalse([entry for entry in entries
                          if entry["no_lazy_flag"] and "version" not in entry["args"]], entries)

    def test_missing_backup_tree_is_not_queried_without_capability(self):
        tree_a = _uncommitted_tree(self.root, "a.txt", "a\n")
        tree_b = _uncommitted_tree(self.root, "b.txt", "b\n")
        self.assertNotIn("error", _record(self.root, tree_a))
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree_a}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree_a))
        self.git("config", "extensions.partialClone", "origin")
        self.git("config", "remote.origin.promisor", "true")
        log_path = self.use_fake_git("reject_no_lazy")
        Path(log_path).unlink(missing_ok=True)
        summary = _record(self.root, tree_b, force=True)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "protected")
        self.assertEqual(summary["pin_protection"]["backup"],
                         {"result": "unavailable",
                          "reason": "on-demand fetch cannot be prevented on this git"})
        self.assertTrue(Path(summary["previous_record_backup"]).is_file())
        self.assertTrue(Path(summary["review_file"]).is_file())
        self.assertEqual(self.git("rev-parse", f"refs/governance/review-trees/tree-{tree_b}").stdout.strip(),
                         tree_b)
        entries = self.log_entries(log_path)
        self.assertFalse([entry for entry in entries if "fetch" in entry["args"]])
        self.assertFalse([entry for entry in entries if _entry_mentions(entry, tree_a)], entries)


class TrustMatrixTests(_RepoCase):
    def setUp(self):
        super().setUp()
        self.tree = self.git("rev-parse", "HEAD^{tree}").stdout.strip()
        self.commit = self.git("rev-parse", "HEAD").stdout.strip()
        self.report = self.root / "report.md"
        self.report.write_text("Reviewed subject.txt at the fixture Git revision.\n", encoding="utf-8")
        self.pinned = hashlib.sha256(self.report.read_bytes()).hexdigest()
        self.record = self.root / "review.md"

    def pins(self, commit, tree, report_hash=None):
        lines = ["# Test review", "- report: report.md"]
        for key, value in (("report_sha256", report_hash or self.pinned),
                           ("snapshot_commit", commit), ("snapshot_tree", tree)):
            if value is not None:
                lines.append(f"- {key}: {value}")
        self.record.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [{"commit": commit, "tree": tree}]

    def verdict(self, commit, tree, **kwargs):
        pins = self.pins(commit, tree, **kwargs)
        individual = review_record.verify_review_trust(self.record, self.root, current_worktree=False)
        batch = review_record.PublishedReviewObjects(self.root, pins).verify(self.record, self.root)
        self.assertEqual(individual["verdict"], batch["verdict"])
        return batch

    def test_pure_tree_missing_is_pruned_with_absent_check(self):
        face = self.verdict(self.commit, "f" * 40)
        self.assertEqual(face["verdict"], "PRUNED")
        tree_check = next(check for check in face["checks"] if check["check"] == "snapshot_tree")
        self.assertEqual(tree_check["state"], "absent")
        self.assertIn("no longer in the object store", face["reason"])

    def test_commit_missing_is_conflict_and_tree_plus_commit_is_conflict(self):
        self.assertEqual(self.verdict("f" * 40, self.tree)["verdict"], "CONFLICT")
        self.assertEqual(self.verdict("f" * 40, "e" * 40)["verdict"], "CONFLICT")

    def test_commit_used_as_tree_is_conflict(self):
        self.assertEqual(self.verdict(self.commit, self.commit)["verdict"], "CONFLICT")

    def test_git_unavailable_is_unknown(self):
        os.environ["PATH"] = str(self.root)
        try:
            self.assertEqual(review_record.verify_review_trust(
                self.record if self.record.exists() else self._write_record(),
                self.root, current_worktree=False)["verdict"], "UNKNOWN")
        finally:
            os.environ["PATH"] = self._old_path

    def _write_record(self):
        self.pins(self.commit, self.tree)
        return self.record

    def test_mixed_faults_never_become_pruned(self):
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "PRUNED")
        self.report.unlink()
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "UNKNOWN")
        self.report.write_text("changed report bytes\n", encoding="utf-8")
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "CONFLICT")
        self.report.write_text("Reviewed subject.txt at the fixture Git revision.\n", encoding="utf-8")
        self.git("symbolic-ref", "HEAD", "refs/heads/unborn")
        self.assertEqual(self.verdict("f" * 40, "f" * 40)["verdict"], "UNKNOWN")
        blob = self.git("hash-object", "subject.txt").stdout.strip()
        with self.record.open("a", encoding="utf-8") as out:
            out.write(f"- snapshot_bind: subject.txt={'0' * len(blob)}\n")
        self.assertEqual(review_record.verify_review_trust(
            self.record, self.root)["verdict"], "CONFLICT")

    def test_tree_missing_with_commit_timeout_or_unreadable_binding_is_not_pruned(self):
        blob = self.git("hash-object", "subject.txt").stdout.strip()
        self.pins(self.commit, "f" * 40)
        self.assertEqual(review_record.verify_review_trust(self.record, self.root)["verdict"], "PRUNED")
        with mock.patch.object(review_record, "_git_output", return_value=None):
            self.assertEqual(review_record.verify_review_trust(
                self.record, self.root)["verdict"], "UNKNOWN")
        real_output = review_record._git_output

        def timeout_commit(root, *args, **kwargs):
            if args and args[0] == "rev-parse" and any(
                    isinstance(arg, str) and arg.endswith("^{commit}") for arg in args):
                return None
            return real_output(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_output", side_effect=timeout_commit):
            face = review_record.verify_review_trust(self.record, self.root)
        self.assertIn(face["verdict"], ("UNKNOWN", "CONFLICT"))
        with self.record.open("a", encoding="utf-8") as out:
            out.write(f"- snapshot_bind: subject.txt={blob}\n")
        self.assertEqual(review_record.verify_review_trust(self.record, self.root)["verdict"], "PRUNED")
        with mock.patch.object(review_record, "_file_binding",
                               return_value={"path": "subject.txt", "hash": "unavailable"}):
            self.assertEqual(review_record.verify_review_trust(
                self.record, self.root)["verdict"], "UNKNOWN")

    def test_partial_clone_missing_tree_is_unverified_not_pruned(self):
        self.git("config", "extensions.partialClone", "origin")
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "UNKNOWN")
        self.assertEqual(self.verdict(self.commit, self.tree)["verdict"], "CLEAN")

    def test_config_query_failure_is_unverified_not_pruned(self):
        self.use_fake_git("config_error")
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "UNKNOWN")

    def test_git_version_string_does_not_gate_judgment(self):
        self.use_fake_git("old_version")
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "PRUNED")
        self.git("config", "extensions.partialClone", "origin")
        self.assertEqual(self.verdict(self.commit, "f" * 40)["verdict"], "UNKNOWN")
        self.assertEqual(self.verdict(self.commit, self.tree)["verdict"], "CLEAN")


class ProbeProtocolTests(_RepoCase):
    def setUp(self):
        super().setUp()
        self.tree = _uncommitted_tree(self.root, "staged.txt", "staged\n")
        self.git("commit", "--allow-empty", "-qm", "second")
        self.commit = self.git("rev-parse", "HEAD").stdout.strip()

    def test_tree_object_state_values(self):
        self.assertEqual(review_record._tree_object_state(self.root, self.tree), "present")
        self.assertEqual(review_record._tree_object_state(self.root, self.commit), "wrong_type")
        self.assertEqual(review_record._tree_object_state(self.root, "f" * 40), "absent")
        self.assertIsNone(review_record._tree_object_state(self.root, "not-an-oid"))

    def test_batch_malformed_voids_and_individual_fallback(self):
        _write_report(self.root, "report.md", self.tree)
        report_hash = hashlib.sha256((self.root / "report.md").read_bytes()).hexdigest()
        record = self.root / "review.md"
        record.write_text(
            "# Test review\n- report: report.md\n"
            f"- report_sha256: {report_hash}\n"
            f"- snapshot_commit: {self.commit}\n"
            f"- snapshot_tree: {self.tree}\n", encoding="utf-8")
        pins = [{"commit": self.commit, "tree": self.tree}]
        real = review_record._git_capture

        def fake_capture(root, *args, **kwargs):
            if args and args[0] == "cat-file" and kwargs.get("input_bytes"):
                payload = kwargs["input_bytes"].decode("ascii", "replace")
                if len(payload.splitlines()) > 1:
                    return response
            return real(root, *args, **kwargs)

        for response in (
                {"returncode": 0, "stdout": b"unexpected\n", "stderr": b""},
                {"returncode": 1, "stdout": b"", "stderr": b"fatal: bad"},
                {"returncode": 0, "stdout": b"", "stderr": b"warning: diagnostic"},
                {"returncode": 0, "stdout": b"truncated\n", "stderr": b""},
                None):
            with self.subTest(response=response):
                with mock.patch.object(review_record, "_git_capture", side_effect=fake_capture) as calls:
                    face = review_record.PublishedReviewObjects(self.root, pins).verify(record, self.root)
                self.assertEqual(face["verdict"], "CLEAN")
                cat_calls = [call for call in calls.call_args_list
                             if call.args and call.args[1] == "cat-file"]
                self.assertGreaterEqual(len(cat_calls), 2)

    def test_root_mismatch_ignores_absent_cache(self):
        _write_report(self.root, "report.md", self.tree)
        report_hash = hashlib.sha256((self.root / "report.md").read_bytes()).hexdigest()
        record = self.root / "review.md"
        record.write_text(
            "# Test review\n- report: report.md\n"
            f"- report_sha256: {report_hash}\n"
            "- snapshot_commit: git:unavailable\n"
            f"- snapshot_tree: {self.tree}\n", encoding="utf-8")
        pins = [{"commit": "git:unavailable", "tree": self.tree}]
        objects = review_record.PublishedReviewObjects(self.root, pins)
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp)
            _make_repo(other)
            (other / "report.md").write_bytes((self.root / "report.md").read_bytes())
            (other / "review.md").write_text(record.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(objects.verify(other / "review.md", other)["verdict"], "PRUNED")

    def test_git_no_lazy_fetch_env_and_capability_cache_isolation(self):
        log_path = self.use_fake_git("normal")
        self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
        review_record._tree_object_state(self.root, self.tree)
        entries = self.log_entries(log_path)
        self.assertTrue(entries)
        self.assertTrue(all(entry["env_no_lazy"] == "1" for entry in entries))
        capability_calls = [entry for entry in entries
                            if entry["no_lazy_flag"] and "version" in entry["args"]]
        self.assertTrue(capability_calls, entries)
        reject_log = self.use_fake_git("reject_no_lazy")
        self.assertFalse(review_record._git_no_lazy_fetch_capability(self.root))
        self.assertFalse(review_record._git_no_lazy_fetch_capability(self.root))
        self.assertTrue(any("--no-lazy-fetch" in entry["args"]
                            for entry in self.log_entries(reject_log)))


    def _batch_pins(self):
        _write_report(self.root, "report.md", self.tree)
        report_hash = hashlib.sha256((self.root / "report.md").read_bytes()).hexdigest()
        record = self.root / "review.md"
        record.write_text(
            "# Test review\n- report: report.md\n"
            f"- report_sha256: {report_hash}\n"
            f"- snapshot_commit: {self.commit}\n"
            f"- snapshot_tree: {self.tree}\n", encoding="utf-8")
        return record, [{"commit": self.commit, "tree": self.tree}]

    def _assert_fallback_expressions(self, capture, output):
        batch_calls = [call for call in capture.call_args_list
                       if call.args[1] == "cat-file" and call.kwargs.get("input_bytes")
                       and call.kwargs["input_bytes"].count(b"\n") > 1]
        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(batch_calls[0].kwargs["input_bytes"].decode().splitlines(),
                         [self.commit + "^{commit}", self.tree])
        tree_calls = [call for call in capture.call_args_list
                      if call.args[1] == "cat-file" and call.kwargs.get("input_bytes")
                      and call.kwargs["input_bytes"].count(b"\n") == 1]
        self.assertEqual(len(tree_calls), 1)
        self.assertEqual(tree_calls[0].kwargs["input_bytes"].decode().splitlines(), [self.tree])
        commit_calls = [call for call in output.call_args_list
                        if call.args[1] == "rev-parse"
                        and any(isinstance(arg, str) and arg.endswith("^{commit}")
                                for arg in call.args[2:])]
        self.assertEqual(len(commit_calls), 1)
        self.assertEqual(commit_calls[0].args[-1], self.commit + "^{commit}")
        self.assertFalse([call for call in output.call_args_list
                          if call.args[1] == "rev-parse" and "HEAD" in call.args[2:]])

    def _assert_batch_fallback_counts(self, capture, output):
        from tests.test_review_record import _git_query_counts
        self.assertEqual(_git_query_counts(capture, output),
                         {"config": 3, "batch": 1, "tree": 1, "commit": 1,
                          "head": 0, "other": []})
        self._assert_fallback_expressions(capture, output)

    def test_batch_same_length_wrong_order_voids_batch(self):
        record, pins = self._batch_pins()
        real = review_record._git_capture

        def swapped(root, *args, **kwargs):
            if args and args[0] == "cat-file" and kwargs.get("input_bytes") and \
                    kwargs["input_bytes"].count(b"\n") > 1:
                return {"returncode": 0,
                        "stdout": f"{self.tree} tree\n{self.commit} commit\n".encode(),
                        "stderr": b""}
            return real(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=swapped) as capture, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            face = review_record.PublishedReviewObjects(self.root, pins).verify(record, self.root)
        self.assertEqual(face["verdict"], "CLEAN")
        self._assert_batch_fallback_counts(capture, output)

    def test_valid_batch_output_with_stderr_voids_batch(self):
        record, pins = self._batch_pins()
        real = review_record._git_capture

        def diagnostic(root, *args, **kwargs):
            if args and args[0] == "cat-file" and kwargs.get("input_bytes") and \
                    kwargs["input_bytes"].count(b"\n") > 1:
                return {"returncode": 0,
                        "stdout": f"{self.commit} commit\n{self.tree} tree\n".encode(),
                        "stderr": b"warning: diagnostic\n"}
            return real(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=diagnostic) as capture, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            face = review_record.PublishedReviewObjects(self.root, pins).verify(record, self.root)
        self.assertEqual(face["verdict"], "CLEAN")
        self._assert_batch_fallback_counts(capture, output)

    def test_individual_fallback_failure_stays_unknown(self):
        record, pins = self._batch_pins()
        real = review_record._git_capture
        for individual_response in (None, {"returncode": 0, "stdout": b"garbage\n", "stderr": b""}):
            with self.subTest(individual_response=individual_response):
                def failing(root, *args, **kwargs):
                    if args and args[0] == "cat-file" and kwargs.get("input_bytes"):
                        if kwargs["input_bytes"].count(b"\n") > 1:
                            return {"returncode": 0, "stdout": b"truncated\n", "stderr": b""}
                        return individual_response
                    return real(root, *args, **kwargs)
                with mock.patch.object(review_record, "_git_capture", side_effect=failing) as calls, \
                        mock.patch.object(review_record, "_git_output",
                                          wraps=review_record._git_output) as output:
                    face = review_record.PublishedReviewObjects(self.root, pins).verify(record, self.root)
                self.assertEqual(face["verdict"], "UNKNOWN")
                tree_check = next(check for check in face["checks"] if check["check"] == "snapshot_tree")
                self.assertEqual(tree_check["state"], "unverified")
                self._assert_fallback_expressions(calls, output)

    def test_root_mismatch_ignores_negative_absent_cache(self):
        report = self.root / "report.md"
        report.write_text("Reviewed subject.txt at the fixture Git revision.\n", encoding="utf-8")
        report_hash = hashlib.sha256(report.read_bytes()).hexdigest()
        record = self.root / "review.md"
        record.write_text(
            "# Test review\n- report: report.md\n"
            f"- report_sha256: {report_hash}\n"
            "- snapshot_commit: git:unavailable\n"
            f"- snapshot_tree: {'f' * 40}\n", encoding="utf-8")
        objects = review_record.PublishedReviewObjects(
            self.root, [{"commit": "git:unavailable", "tree": "f" * 40}])
        self.assertEqual(objects.verify(record, self.root)["verdict"], "PRUNED")
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp)
            (other / "report.md").write_bytes(report.read_bytes())
            other_record = other / "review.md"
            other_record.write_text(record.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(objects.verify(other_record, other)["verdict"], "UNKNOWN")

    def test_capability_requires_strict_version_output_and_false_on_errors(self):
        for mode in ("bad_version", "stderr_version", "version_fail"):
            with self.subTest(mode=mode):
                self.use_fake_git(mode)
                self.assertFalse(review_record._git_no_lazy_fetch_capability(self.root))
        with mock.patch.object(review_record, "_git_capture", return_value=None):
            review_record._reset_git_capability_cache()
            self.assertFalse(review_record._git_no_lazy_fetch_capability(self.root))

    def test_capability_cache_tracks_executable_path_reuse_and_switches(self):
        folder = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(shutil.rmtree, folder, True)
        log_path = folder / "git.log"
        bin_dir = folder / "bin"
        _install_fake_git(bin_dir, log_path, "normal")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + (self._old_path or "")
        review_record._reset_git_capability_cache()
        self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
        _install_fake_git(bin_dir, log_path, "reject_no_lazy")
        self.assertFalse(review_record._git_no_lazy_fetch_capability(self.root))
        folder2 = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(shutil.rmtree, folder2, True)
        _install_fake_git(folder2 / "bin", folder2 / "git.log", "normal")
        os.environ["PATH"] = str(folder2 / "bin") + os.pathsep + (self._old_path or "")
        self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))

    def test_capability_version_grammar_and_stat_failure_identity(self):
        for mode, expected in (("unix_version", True), ("windows_version", True),
                               ("apple_version", False)):
            with self.subTest(mode=mode):
                self.use_fake_git(mode)
                self.assertEqual(review_record._git_no_lazy_fetch_capability(self.root), expected)
        response = {"returncode": 0, "stdout": b"git version 2.43.0\n", "stderr": b""}
        with mock.patch.object(review_record, "_git_capture", return_value=response) as probe, \
                mock.patch.object(review_record.os, "stat", side_effect=OSError("stat unavailable")):
            review_record._reset_git_capability_cache()
            self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
            self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
            self.assertEqual(probe.call_count, 2)
        with mock.patch.object(review_record, "_git_capture", return_value=response) as probe:
            review_record._reset_git_capability_cache()
            self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
            self.assertTrue(review_record._git_no_lazy_fetch_capability(self.root))
            self.assertEqual(probe.call_count, 1)

    def test_version_grammar_actual_call_contrast(self):
        for mode, expected in (("unix_version", True), ("windows_version", True),
                               ("apple_version", False), ("bad_version", False)):
            with self.subTest(mode=mode):
                log_path = self.use_fake_git(mode)
                Path(log_path).unlink(missing_ok=True)
                self.assertEqual(review_record._git_no_lazy_fetch_capability(self.root), expected)
                state = review_record._tree_object_state(
                    self.root, self.tree, no_lazy_fetch=expected)
                self.assertEqual(state, "present")
                entries = self.log_entries(log_path)
                cat_entries = [entry for entry in entries if "cat-file" in entry["args"]]
                self.assertEqual(len(cat_entries), 1, cat_entries)
                entry = cat_entries[0]
                self.assertEqual(entry["no_lazy_flag"], expected)
                self.assertIn("--batch-check=%(objectname) %(objecttype)", entry["args"])
                self.assertEqual(entry["input"].splitlines(), [self.tree])
                self.assertFalse([item for item in entry["args"] if item == "fetch"])

    def test_version_grammar_contract_examples(self):
        cases = (
            ("git version 2.43.0\n", True),
            ("git version 2.52.0.windows.1\n", True),
            ("git version 2.43\n", True),
            ("git version 2.43.0.1\n", True),
            ("git version 3.0.0\n", True),
            ("git version 2\n", False),
            ("git version 2.43.0.windows\n", False),
            ("git version 2.43.0.windows.1.2\n", False),
            ("git version 2.43.0 extra\n", False),
            ("git version 2.39.5 (Apple Git-154)\n", False),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                response = {"returncode": 0, "stdout": text.encode("utf-8"), "stderr": b""}
                with mock.patch.object(review_record, "_git_capture", return_value=response):
                    review_record._reset_git_capability_cache()
                    self.assertEqual(review_record._git_no_lazy_fetch_capability(self.root), expected)

    def test_shared_object_protocol_module(self):
        import review_pin_objects as rpo
        self.assertEqual(rpo.parse_bare_object_line(f"{self.tree} tree"), (self.tree, "tree"))
        self.assertEqual(rpo.parse_bare_object_line(
            f"{self.commit} commit", expected_oid=self.commit), (self.commit, "commit"))
        self.assertIsNone(rpo.parse_bare_object_line(f"{self.tree} tree", expected_oid=self.commit))
        self.assertIsNone(rpo.parse_bare_object_line(f"{self.tree} tree extra"))
        self.assertIsNone(rpo.parse_bare_object_line(f"{self.tree} unknown"))
        self.assertIsNone(rpo.parse_bare_object_line("not-an-oid tree"))
        lines = [f"{self.commit} commit", f"{self.tree} tree"]
        self.assertEqual(rpo.parse_bare_object_lines(lines, [self.commit, self.tree]),
                         [(self.commit, "commit"), (self.tree, "tree")])
        self.assertIsNone(rpo.parse_bare_object_lines(list(reversed(lines)), [self.commit, self.tree]))
        self.assertEqual(rpo.tree_state_from_object_type("tree"), "present")
        self.assertEqual(rpo.tree_state_from_object_type("missing"), "absent")
        self.assertEqual(rpo.tree_state_from_object_type("commit"), "wrong_type")
        self.assertIsNone(rpo.tree_state_from_object_type("unknown"))
        self.assertTrue(rpo.tree_is_protected("present", self.tree, {self.tree}))
        self.assertFalse(rpo.tree_is_protected("wrong_type", self.tree, {self.tree}))
        full = rpo.local_query_eligibility("full", False)
        self.assertEqual((full["allowed"], full["no_lazy_fetch"], full["partial"]), (True, False, False))
        partial = rpo.local_query_eligibility("partial", True)
        self.assertEqual((partial["allowed"], partial["no_lazy_fetch"], partial["partial"]),
                         (True, True, True))
        skipped = rpo.local_query_eligibility("partial", False)
        self.assertEqual((skipped["allowed"], skipped["skip_reason"]),
                         (False, "on-demand fetch cannot be prevented on this git"))
        unknown = rpo.local_query_eligibility("unknown", True)
        self.assertFalse(unknown["allowed"])
        self.assertEqual(review_record._tree_object_state(self.root, self.tree), "present")
        self.assertEqual(review_record._tree_states_batch(self.root, [self.tree, self.commit, "f" * 40]),
                         {self.tree: "present", self.commit: "wrong_type", "f" * 40: "absent"})


class InventoryTests(_RepoCase):
    def pin_record(self, name, tree):
        gov = self.root / ".governance"
        gov.mkdir(exist_ok=True)
        (gov / name).write_text(
            "# Review Record (machine-written by review-record)\n\n"
            f"- snapshot_tree: {tree}\n", encoding="utf-8")

    def run_pins(self, **options):
        args = SimpleNamespace(status=False, protect=False, format="json")
        for key, value in options.items():
            setattr(args, key, value)
        buffer = io.StringIO()
        code = 0
        with redirect_stdout(buffer):
            try:
                review_record.cmd_review_pins(args, host_root=self.root)
            except SystemExit as exc:
                code = exc.code
        return code, buffer.getvalue()

    def test_inventory_counts_and_status_readonly(self):
        present = _uncommitted_tree(self.root, "a.txt", "a\n")
        missing = "f" * 40
        self.pin_record("review-FIX-715-R0.md", present)
        self.pin_record("review-FIX-716-R0.md", present)
        self.pin_record("review-FIX-717-R0.md", missing)
        self.pin_record("review-FIX-715-R0.pre-20260101T000000.md", present)
        before = self.git("for-each-ref", "--format=%(refname) %(objectname)",
                          "refs/governance/review-trees/").stdout
        inventory = review_record.review_pin_inventory(self.root)
        self.assertTrue(inventory["complete"])
        self.assertEqual(inventory["records"], 4)
        self.assertEqual(inventory["tree_pins"], 4)
        self.assertEqual(inventory["distinct_trees"], 2)
        self.assertEqual(inventory["present"], 3)
        self.assertEqual(inventory["protected"], 0)
        self.assertEqual(inventory["unprotected"], 3)
        self.assertEqual(inventory["missing"], 1)
        self.assertEqual(inventory["unresolved"], 0)
        self.assertIn("review-FIX-717-R0.md", inventory["missing_records"])
        self.assertEqual(before, self.git(
            "for-each-ref", "--format=%(refname) %(objectname)",
            "refs/governance/review-trees/").stdout)
        code, output = self.run_pins(status=True, format="json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), inventory)
        code, output = self.run_pins(status=True, format="text")
        self.assertEqual(code, 0)
        self.assertIn("review pins", output.splitlines()[0].lower())

    def test_inventory_protect_idempotent_and_partial_failure(self):
        tree_a = _uncommitted_tree(self.root, "a.txt", "a\n")
        tree_b = _uncommitted_tree(self.root, "b.txt", "b\n")
        self.pin_record("review-FIX-715-R0.md", tree_a)
        self.pin_record("review-FIX-716-R0.md", tree_b)
        first = review_record.protect_review_pins(self.root)
        self.assertEqual((first["created"], first["failed"], first["remaining_unprotected"]),
                         (2, [], 0))
        second = review_record.protect_review_pins(self.root)
        self.assertEqual((second["created"], second["kept"], second["remaining_unprotected"]),
                         (0, 2, 0))
        code, output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["created"], 0)

        other = _uncommitted_tree(self.root, "c.txt", "c\n")
        self.pin_record("review-FIX-717-R0.md", other)
        self.git("update-ref", "refs/governance/review-trees/review-target", tree_a)
        self.git("symbolic-ref", f"refs/governance/review-trees/tree-{other}",
                 "refs/governance/review-trees/review-target")
        partial = review_record.protect_review_pins(self.root)
        self.assertEqual(len(partial["failed"]), 1)
        self.assertEqual(partial["failed"][0]["tree"], other)
        self.assertEqual(partial["remaining_unprotected"], 1)
        code, output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 1, output)

    def test_real_cli_status_and_protect_roundtrip(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        self.pin_record("review-FIX-715-R0.md", tree)

        def cli(*args):
            return subprocess.run(
                [sys.executable, "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py"),
                 "--project-root", str(self.root), "review-pins", *args],
                cwd=self.root, env=clean_git_env(),
                capture_output=True, encoding="utf-8")

        status = cli("--status", "--format", "json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        inventory = json.loads(status.stdout)
        self.assertEqual(inventory["tree_pins"], 1)
        self.assertEqual(inventory["present"], 1)
        self.assertEqual(inventory["protected"], 0)
        self.assertEqual(inventory["unprotected"], 1)
        self.assertTrue(inventory["complete"])
        protected = cli("--protect", "--format", "json")
        self.assertEqual(protected.returncode, 0, protected.stdout + protected.stderr)
        result = json.loads(protected.stdout)
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["remaining_unprotected"], 0)
        self.assertTrue(result["complete"])
        self.assertEqual(self.git("rev-parse", f"refs/governance/review-trees/tree-{tree}").stdout.strip(), tree)
        text = cli("--status", "--format", "text")
        self.assertEqual(text.returncode, 0, text.stdout + text.stderr)
        first = text.stdout.splitlines()[0]
        self.assertIn("review pins", first.lower())
        self.assertIn("protected 1", first)

    def test_protect_keeps_present_protected_tree(self):
        tree = _uncommitted_tree(self.root, "present.txt", "present\n")
        self.pin_record("review-FIX-715-R0.md", tree)
        self.git("update-ref", "refs/governance/review-trees/review-present", tree)
        inventory = review_record.review_pin_inventory(self.root)
        self.assertEqual((inventory["protected"], inventory["unprotected"], inventory["complete"]),
                         (1, 0, True))
        result = review_record.protect_review_pins(self.root)
        self.assertEqual((result["created"], result["kept"], result["failed"],
                          result["remaining_unprotected"], result["complete"]),
                         (0, 1, [], 0, True))
        code, _output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 0)

    def test_protect_does_not_count_wrong_type_ref_as_kept(self):
        commit = self.git("rev-parse", "HEAD").stdout.strip()
        self.pin_record("review-FIX-715-R0.md", commit)
        self.git("update-ref", "refs/governance/review-trees/review-wrong", commit)
        inventory = review_record.review_pin_inventory(self.root)
        self.assertEqual((inventory["protected"], inventory["present"],
                          inventory["unresolved"], inventory["complete"]), (0, 0, 1, False))
        result = review_record.protect_review_pins(self.root)
        self.assertEqual((result["created"], result["kept"], len(result["failed"]),
                          result["remaining_unprotected"], result["complete"]),
                         (0, 0, 1, 1, False))
        self.assertIn("wrong_type", result["failed"][0]["reason"])
        code, _output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 1)

    def test_protect_does_not_count_dangling_ref_as_kept(self):
        missing = "f" * 40
        self.pin_record("review-FIX-715-R0.md", missing)
        ref = self.root / ".git" / "refs" / "governance" / "review-trees" / "review-dangling"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(missing + "\n", encoding="ascii")
        inventory = review_record.review_pin_inventory(self.root)
        self.assertEqual((inventory["protected"], inventory["missing"],
                          inventory["complete"]), (0, 1, True))
        result = review_record.protect_review_pins(self.root)
        self.assertEqual((result["created"], result["kept"], result["failed"],
                          result["remaining_unprotected"], result["missing"], result["complete"]),
                         (0, 0, [], 0, 1, True))
        self.assertEqual(self.git("for-each-ref", "--format=%(objectname)",
                                  "refs/governance/review-trees/").stdout.strip(), missing)
        code, _output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 0)

    def test_protect_does_not_count_unverified_ref_as_kept(self):
        tree = _uncommitted_tree(self.root, "unverified.txt", "unverified\n")
        self.pin_record("review-FIX-715-R0.md", tree)
        self.git("update-ref", "refs/governance/review-trees/review-unverified", tree)
        real = review_record._git_capture

        def no_cat(root, *args, **kwargs):
            if args and args[0] == "cat-file":
                return None
            return real(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=no_cat):
            inventory = review_record.review_pin_inventory(self.root)
            self.assertEqual((inventory["protected"], inventory["unresolved"],
                              inventory["complete"]), (0, 1, False))
            result = review_record.protect_review_pins(self.root)
            code, _output = self.run_pins(protect=True, format="json")
        self.assertEqual((result["created"], result["kept"], len(result["failed"]),
                          result["remaining_unprotected"], result["complete"]),
                         (0, 0, 1, 1, False))
        self.assertIn("unverified", result["failed"][0]["reason"])
        self.assertEqual(code, 1)

    def test_unreadable_record_exits_two_for_status_and_protect(self):
        gov = self.root / ".governance"
        gov.mkdir(exist_ok=True)
        (gov / "review-FIX-715-R0.md").write_bytes(b"\xff\xfe")
        inventory = review_record.review_pin_inventory(self.root)
        self.assertFalse(inventory["complete"])
        self.assertIsNone(inventory["records"])
        self.assertIsNone(inventory["tree_pins"])
        self.assertIn("cannot read review record", inventory["reason"])
        code, _output = self.run_pins(status=True, format="json")
        self.assertEqual(code, 2)
        code, _output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 2)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)",
                                  "refs/governance/review-trees/").stdout, "")

    def test_unreadable_governance_directory_is_not_empty_inventory(self):
        (self.root / ".governance").mkdir(exist_ok=True)
        with mock.patch.object(review_record.os, "scandir",
                               side_effect=PermissionError("directory denied")):
            inventory = review_record.review_pin_inventory(self.root)
            self.assertFalse(inventory["complete"])
            self.assertIsNone(inventory["records"])
            self.assertIsNone(inventory["tree_pins"])
            self.assertIn("cannot list review records", inventory["reason"])
            code, _output = self.run_pins(status=True, format="json")
            self.assertEqual(code, 2)
            code, _output = self.run_pins(protect=True, format="json")
            self.assertEqual(code, 2)

    def test_symbolic_ref_diagnostic_is_not_confirmed_protection(self):
        tree = _uncommitted_tree(self.root, "same.txt", "same\n")
        ref = f"refs/governance/review-trees/tree-{tree}"
        self.git("update-ref", ref, tree)
        real = review_record._git_capture

        def diagnostic(root, *args, **kwargs):
            if args and args[0] == "symbolic-ref":
                return {"returncode": 0,
                        "stdout": b"refs/governance/review-trees/review-target\n",
                        "stderr": b"warning: symbolic-ref diagnostic\n"}
            return real(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=diagnostic):
            symbolic, existing, error = review_record._read_ref_target(self.root, ref)
            outcome = review_record._protect_tree(self.root, tree, verified_present=True)
        self.assertTrue(error)
        self.assertIsNone(symbolic)
        self.assertIsNone(existing)
        self.assertEqual(outcome["result"], "unavailable")
        self.assertIn("symbolic", outcome["detail"])

    def test_inventory_skips_partial_clone_without_capability(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        self.pin_record("review-FIX-715-R0.md", tree)
        self.git("config", "extensions.partialClone", "origin")
        self.git("config", "remote.origin.promisor", "true")
        log_path = self.use_fake_git("reject_no_lazy")
        Path(log_path).unlink(missing_ok=True)
        inventory = review_record.review_pin_inventory(self.root)
        self.assertFalse(inventory["complete"])
        self.assertEqual(inventory["reason"],
                         "inventory skipped: on-demand fetch cannot be prevented on this git")
        self.assertEqual(inventory["tree_pins"], 1)
        for key in ("present", "protected", "missing", "unresolved"):
            self.assertIsNone(inventory[key], key)
        entries = self.log_entries(log_path)
        self.assertFalse([entry for entry in entries if "cat-file" in entry["args"]])
        self.assertFalse([entry for entry in entries if "fetch" in entry["args"]])
        code, output = self.run_pins(status=True, format="text")
        self.assertEqual(code, 0)
        self.assertIn("complete: false", output.splitlines()[0])
        self.assertIn("inventory skipped", output.splitlines()[0])
        code, output = self.run_pins(protect=True, format="json")
        self.assertEqual(code, 2)
        self.assertIn("inventory skipped", json.loads(output)["reason"])
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)",
                                  "refs/governance/review-trees/").stdout, "")

    def test_config_fixtures_decide_completeness(self):
        config = self.root / ".git" / "config"
        base = config.read_text(encoding="utf-8")

        def write(extra):
            config.write_text(base + extra, encoding="utf-8")

        cases = [
            ("", "full"),
            ('\n[extensions]\n\tpartialClone = origin\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = true\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = false\n', "full"),
            ('\n[extensions]\n\tpartialClone = origin\n[remote "origin"]\n\tpromisor = false\n', "partial"),
            ('\n[extensions]\n\tpartialClone = false\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = \n', "full"),
            ('\n[remote "origin"]\n\tpromisor = TRUE\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = Yes\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = ON\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = 1\n', "partial"),
            ('\n[remote "origin"]\n\tpromisor = False\n', "full"),
            ('\n[remote "origin"]\n\tpromisor = No\n', "full"),
            ('\n[remote "origin"]\n\tpromisor = OFF\n', "full"),
            ('\n[remote "origin"]\n\tpromisor = 0\n', "full"),
            ('\n[remote "origin"]\n\tpromisor = Maybe\n', "unknown"),
            ('\n[remote "origin"]\n\tpartialclonefilter = blob:none\n', "partial"),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                write(extra)
                self.assertEqual(review_record._clone_completeness(self.root), expected)
        config.write_text(base, encoding="utf-8")
        self.use_fake_git("config_error")
        self.assertEqual(review_record._clone_completeness(self.root), "unknown")

    def test_partial_clone_with_capability_uses_flag_and_protects(self):
        tree = _uncommitted_tree(self.root, "a.txt", "a\n")
        self.pin_record("review-FIX-715-R0.md", tree)
        self.git("config", "extensions.partialClone", "origin")
        log_path = self.use_fake_git("normal")
        Path(log_path).unlink(missing_ok=True)
        inventory = review_record.review_pin_inventory(self.root)
        self.assertFalse(inventory["complete"])
        self.assertNotIn("inventory skipped", inventory.get("reason", ""))
        self.assertEqual(inventory["present"], 1)
        self.assertEqual(inventory["unprotected"], 1)
        self.assertIsNone(inventory["missing"])
        entries = [entry for entry in self.log_entries(log_path)
                   if "cat-file" in entry["args"] or "for-each-ref" in entry["args"]]
        self.assertTrue(entries)
        self.assertTrue(all(entry["no_lazy_flag"] for entry in entries), entries)
        result = review_record.protect_review_pins(self.root)
        self.assertEqual(result["created"], 1)
        self.assertEqual(self.git("rev-parse", f"refs/governance/review-trees/tree-{tree}").stdout.strip(), tree)

    def test_startup_and_inventory_query_scope_increment(self):
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Pin the tree",
                            acceptance="The reviewed tree survives")
        trees = []
        for index, (result, round_n) in enumerate((("NEEDS_CHANGE", 0), ("APPROVED", 1))):
            tree = _uncommitted_tree(self.root, f"tree{index}.txt", f"tree {index}\n")
            report = self.root / f"report{index}.md"
            report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **{result}**\n", encoding="utf-8")
            record = review_record.write_review_record(
                root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=round_n,
                reviewer="QA", result=result, report_path=report.name, bind_tree=tree)
            self.assertNotIn("error", record, record)
            trees.append(tree)
        origin = Path(tempfile.mkdtemp(dir=str(self.root.parent))) / "origin.git"
        self.addCleanup(shutil.rmtree, origin.parent, True)
        subprocess.run([_REAL_GIT, "clone", "--bare", "--quiet", str(self.root), str(origin)],
                       env=clean_git_env(), check=True)
        _git(origin, "config", "uploadpack.allowFilter", "true")
        self.git("remote", "add", "origin", origin.as_uri())
        self.git("config", "extensions.partialClone", "origin")
        self.git("config", "remote.origin.promisor", "true")
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{trees[0]}", check=False)
        self.assertTrue(_delete_loose_object(self.root, trees[0]))

        log_path = self.use_fake_git("normal")
        Path(log_path).unlink(missing_ok=True)
        state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        self.assertEqual(state["units"][0]["runtime_status"], "completed")
        startup_count = len(self.log_entries(log_path))
        inventory = review_record.review_pin_inventory(self.root)
        self.assertFalse(inventory["complete"])
        self.assertEqual(inventory["present"], 1)
        self.assertEqual(inventory["protected"], 1)
        self.assertEqual(inventory["unprotected"], 0)
        self.assertEqual(inventory["unresolved"], 1)
        self.assertIsNone(inventory["missing"])
        entries = self.log_entries(log_path)[startup_count:]
        cat_entries = [entry for entry in entries if "cat-file" in entry["args"]]
        self.assertTrue(cat_entries)
        self.assertTrue(all(entry["no_lazy_flag"] for entry in cat_entries), cat_entries)
        self.assertFalse([entry for entry in entries if "fetch" in entry["args"]])

        reject_log = self.use_fake_git("reject_no_lazy")
        Path(reject_log).unlink(missing_ok=True)
        state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        before = len(self.log_entries(reject_log))
        inventory = review_record.review_pin_inventory(self.root)
        self.assertEqual(inventory["reason"],
                         "inventory skipped: on-demand fetch cannot be prevented on this git")
        self.assertIsNone(inventory["present"])
        new_entries = self.log_entries(reject_log)[before:]
        self.assertFalse([entry for entry in new_entries
                          if "cat-file" in entry["args"] or "fetch" in entry["args"]], new_entries)


class PartialCloneFetchTests(_RepoCase):
    def _make_origin(self):
        folder = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(shutil.rmtree, folder, True)
        origin = folder / "origin.git"
        seed = folder / "seed"
        subprocess.run([_REAL_GIT, "init", "--bare", "--quiet", str(origin)],
                       env=clean_git_env(), check=True)
        _git(origin, "config", "uploadpack.allowFilter", "true")
        subprocess.run([_REAL_GIT, "init", "--quiet", str(seed)],
                       env=clean_git_env(), check=True)
        for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"),
                           ("commit.gpgsign", "false")):
            _git(seed, "config", key, value)
        (seed / "a.txt").write_text("base\n", encoding="utf-8")
        _git(seed, "add", "a.txt")
        _git(seed, "commit", "-qm", "base")
        _git(seed, "branch", "-M", "main")
        _git(seed, "push", "-q", origin.as_uri(), "main")
        return folder, origin, seed

    def _push_late_commit(self, seed, origin):
        (seed / "late.txt").write_text("late\n", encoding="utf-8")
        _git(seed, "add", "late.txt")
        _git(seed, "commit", "-qm", "late")
        _git(seed, "push", "-q", origin.as_uri(), "main")
        late_tree = _git(origin, "rev-parse", "main^{tree}").stdout.strip()
        late_blob = _git(origin, "rev-parse", "main:late.txt").stdout.strip()
        return late_tree, late_blob

    def _clone_work(self, origin, folder, name):
        dest = folder / name
        subprocess.run(
            [_REAL_GIT, "clone", "--quiet", "--no-local", "--no-checkout",
             "--filter=blob:none", "--branch", "main", origin.as_uri(), str(dest)],
            env=clean_git_env(), check=True)
        wrapper_dir = folder / (name + "-uploadpack")
        wrapper_dir.mkdir()
        log = wrapper_dir / "uploadpack.log"
        exec_path = Path(subprocess.check_output(
            [_REAL_GIT, "--exec-path"], env=clean_git_env(), text=True).strip())
        candidate = exec_path / "git-upload-pack.exe"
        if not candidate.exists():
            candidate = exec_path / "git-upload-pack"
        if not candidate.exists():
            candidate = Path(shutil.which("git-upload-pack") or "git-upload-pack")
            if os.name == "nt" and candidate.suffix.lower() == ".exe":
                candidate = candidate.parent / (candidate.stem + ".exe")
        real_upload = candidate.as_posix()
        script = wrapper_dir / "uploadpack.sh"
        script.write_text(
            '#!/bin/sh\n'
            f'printf "%s\\n" "$@" >> "{log.as_posix()}"\n'
            f'exec "{real_upload}" "$@"\n', encoding="utf-8", newline="\n")
        script.chmod(0o755)
        _git(dest, "config", "remote.origin.uploadpack", script.as_posix())
        return dest, log

    def _filter_only(self, work):
        for key in ("remote.origin.promisor", "extensions.partialClone"):
            _git(work, "config", "--unset", key, check=False)
        _git(work, "config", "remote.origin.partialclonefilter", "blob:none")
        self.assertEqual(_git(work, "config", "--get", "extensions.partialClone", check=False).returncode, 1)
        self.assertEqual(_git(work, "config", "--get", "remote.origin.promisor", check=False).returncode, 1)
        self.assertEqual(_git(work, "config", "--get", "remote.origin.partialclonefilter").stdout.strip(),
                         "blob:none")

    @staticmethod
    def _log_lines(path):
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_positive_control_uploadpack_counter_sees_fetch(self):
        folder, origin, seed = self._make_origin()
        _late_tree, late_blob = self._push_late_commit(seed, origin)
        positive, positive_log = self._clone_work(origin, folder, "positive")
        self._filter_only(positive)
        env = clean_git_env()
        proc = subprocess.run([_REAL_GIT, "-C", str(positive), "cat-file", "-t", late_blob],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self._log_lines(positive_log),
                        "positive control did not observe a real lazy fetch")

    def test_partialclonefilter_only_inventory_and_protect_never_fetch(self):
        folder, origin, seed = self._make_origin()
        work, upload_log = self._clone_work(origin, folder, "work")
        late_tree, _late_blob = self._push_late_commit(seed, origin)
        self._filter_only(work)
        gov = work / ".governance"
        gov.mkdir()
        (gov / "review-FIX-715-R0.md").write_text(
            "# Review Record (machine-written by review-record)\n\n"
            f"- reviewer: Reviewer\n- snapshot_tree: {late_tree}\n", encoding="utf-8")
        log_path = self.use_fake_git("observe")
        capable = review_record._git_no_lazy_fetch_capability(work)
        self.assertIsInstance(capable, bool)
        self.assertEqual(review_record._clone_completeness(work), "partial")

        before_inventory = len(self.log_entries(log_path))
        inventory = review_record.review_pin_inventory(work)
        inventory_entries = self.log_entries(log_path)[before_inventory:]
        self.assertFalse(inventory["complete"])
        self.assertFalse([entry for entry in inventory_entries if "fetch" in entry["args"]],
                         inventory_entries)
        self.assertEqual(self._log_lines(upload_log), [])

        if capable:
            self.assertEqual(inventory["reason"], "partial clone: absent trees are unverified")
            self.assertEqual((inventory["tree_pins"], inventory["present"], inventory["protected"],
                              inventory["unprotected"], inventory["missing"], inventory["unresolved"]),
                             (1, 0, 0, 0, None, 1))
            cat_entries = [entry for entry in inventory_entries if "cat-file" in entry["args"]]
            self.assertEqual(len(cat_entries), 1, cat_entries)
            self.assertEqual(cat_entries[0]["input"].splitlines(), [late_tree])
            self.assertTrue(cat_entries[0]["no_lazy_flag"], cat_entries)
            ref_entries = [entry for entry in inventory_entries if "for-each-ref" in entry["args"]]
            self.assertTrue(ref_entries)
            self.assertTrue(all(entry["no_lazy_flag"] for entry in ref_entries), ref_entries)
        else:
            self.assertEqual(inventory["reason"],
                             "inventory skipped: on-demand fetch cannot be prevented on this git")
            for key in ("present", "protected", "unprotected", "missing", "unresolved"):
                self.assertIsNone(inventory[key], key)
            self.assertFalse([entry for entry in inventory_entries
                              if "cat-file" in entry["args"] or "for-each-ref" in entry["args"]],
                             inventory_entries)
            self.assertFalse([entry for entry in inventory_entries if _entry_mentions(entry, late_tree)],
                             inventory_entries)

        before_protect = len(self.log_entries(log_path))
        result = review_record.protect_review_pins(work)
        protect_entries = self.log_entries(log_path)[before_protect:]
        self.assertFalse([entry for entry in protect_entries if "fetch" in entry["args"]],
                         protect_entries)
        self.assertEqual(self._log_lines(upload_log), [])
        if capable:
            self.assertEqual((result["created"], result["kept"], len(result["failed"]),
                              result["remaining_unprotected"], result["missing"], result["complete"]),
                             (0, 0, 1, 1, None, False))
            cat_entries = [entry for entry in protect_entries if "cat-file" in entry["args"]]
            self.assertEqual(len(cat_entries), 1, cat_entries)
            self.assertEqual(cat_entries[0]["input"].splitlines(), [late_tree])
            self.assertTrue(cat_entries[0]["no_lazy_flag"], cat_entries)
        else:
            self.assertFalse(result["complete"])
            self.assertIsNone(result["remaining_unprotected"])
            self.assertIn("inventory skipped", result["reason"])
            self.assertFalse([entry for entry in protect_entries
                              if "cat-file" in entry["args"] or "for-each-ref" in entry["args"]],
                             protect_entries)
            self.assertFalse([entry for entry in protect_entries if _entry_mentions(entry, late_tree)],
                             protect_entries)
            self.assertEqual(_git(work, "for-each-ref", "--format=%(refname)",
                                  "refs/governance/review-trees/").stdout, "")

    def test_partialclonefilter_only_without_capability_skips_inventory_and_backup(self):
        folder, origin, seed = self._make_origin()
        work, upload_log = self._clone_work(origin, folder, "work")
        late_tree, _late_blob = self._push_late_commit(seed, origin)
        self._filter_only(work)
        new_tree = _uncommitted_tree(work, "new.txt", "new\n")
        gov = work / ".governance"
        gov.mkdir()
        (gov / "review-FIX-715-R0.md").write_text(
            "# Review Record (machine-written by review-record)\n\n"
            f"- reviewer: Reviewer\n- snapshot_tree: {late_tree}\n", encoding="utf-8")
        # Controlled old-Git substitute: rejects --no-lazy-fetch with exit 129
        # and the observed Ubuntu Git 2.43 diagnostic, then delegates other
        # commands to the real Git. It is not a real old Git; the product must
        # skip the old-tree query without relying on any fetch prevention.
        log_path = self.use_fake_git("reject_no_lazy")
        self.assertFalse(review_record._git_no_lazy_fetch_capability(work))
        self.assertEqual(review_record._clone_completeness(work), "partial")
        inventory = review_record.review_pin_inventory(work)
        self.assertFalse(inventory["complete"])
        self.assertEqual(inventory["reason"],
                         "inventory skipped: on-demand fetch cannot be prevented on this git")
        for key in ("present", "protected", "unprotected", "missing", "unresolved"):
            self.assertIsNone(inventory[key], key)
        entries = self.log_entries(log_path)
        self.assertFalse([entry for entry in entries
                          if "cat-file" in entry["args"] or "for-each-ref" in entry["args"]
                          or "fetch" in entry["args"]], entries)
        self.assertFalse([entry for entry in entries if _entry_mentions(entry, late_tree)], entries)
        self.assertEqual(self._log_lines(upload_log), [])
        skipped = review_record.protect_review_pins(work)
        self.assertFalse(skipped["complete"])
        self.assertIsNone(skipped["remaining_unprotected"])
        self.assertIn("inventory skipped", skipped["reason"])
        self.assertEqual(_git(work, "for-each-ref", "--format=%(refname)",
                              "refs/governance/review-trees/").stdout, "")
        before = len(self.log_entries(log_path))
        summary = _record(work, new_tree, force=True)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["pin_protection"]["result"], "protected")
        self.assertEqual(summary["pin_protection"]["backup"],
                         {"result": "unavailable",
                          "reason": "on-demand fetch cannot be prevented on this git"})
        self.assertTrue(Path(summary["previous_record_backup"]).is_file())
        self.assertTrue(Path(summary["review_file"]).is_file())
        self.assertEqual(_git(work, "rev-parse", f"refs/governance/review-trees/tree-{new_tree}").stdout.strip(),
                         new_tree)
        new_entries = self.log_entries(log_path)[before:]
        self.assertFalse([entry for entry in new_entries if "fetch" in entry["args"]], new_entries)
        self.assertFalse([entry for entry in new_entries if _entry_mentions(entry, late_tree)],
                         new_entries)
        self.assertEqual(self._log_lines(upload_log), [])

    def test_partialclonefilter_only_config_or_probe_failure_skips_queries_and_fetches(self):
        for mode in ("version_fail", "config_error"):
            with self.subTest(mode=mode):
                folder, origin, seed = self._make_origin()
                work, upload_log = self._clone_work(origin, folder, "work-" + mode)
                late_tree, _late_blob = self._push_late_commit(seed, origin)
                self._filter_only(work)
                gov = work / ".governance"
                gov.mkdir()
                (gov / "review-FIX-715-R0.md").write_text(
                    "# Review Record (machine-written by review-record)\n\n"
                    f"- reviewer: Reviewer\n- snapshot_tree: {late_tree}\n", encoding="utf-8")
                log_path = self.use_fake_git(mode)
                Path(log_path).unlink(missing_ok=True)
                inventory = review_record.review_pin_inventory(work)
                self.assertFalse(inventory["complete"])
                self.assertEqual(inventory["reason"],
                                 "inventory skipped: on-demand fetch cannot be prevented on this git")
                for key in ("present", "protected", "missing", "unresolved"):
                    self.assertIsNone(inventory[key], key)
                result = review_record.protect_review_pins(work)
                self.assertFalse(result["complete"])
                self.assertIsNone(result["remaining_unprotected"])
                self.assertIn("inventory skipped", result["reason"])
                entries = self.log_entries(log_path)
                self.assertFalse([entry for entry in entries
                                  if "cat-file" in entry["args"] or "fetch" in entry["args"]], entries)
                self.assertFalse([entry for entry in entries if _entry_mentions(entry, late_tree)], entries)
                self.assertEqual(self._log_lines(upload_log), [])


class HistoryPurposeTests(_RepoCase):
    def completed_unit_with_missing_tree(self, task="FIX-715"):
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Review evidence",
                            acceptance="The review is verified")
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=0,
            reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        return task, tree, record["review_id"]

    def completed_unit_with_present_tree(self, task="FIX-715"):
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Review evidence",
                            acceptance="The review is verified")
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=0,
            reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        return task, tree, record["review_id"], Path(record["review_file"])

    @contextmanager
    def _second_read_returns(self, machine, altered):
        original_read = Path.read_text
        reads = []

        def reading(path, *args, **kwargs):
            if path == machine:
                reads.append(path)
                if len(reads) > 1:
                    return altered
            return original_read(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", reading):
            yield reads

    def test_closed_unit_history_discloses_while_authorize_still_refuses(self):
        task, tree, review_id = self.completed_unit_with_missing_tree()
        state = governance_readers.loop_state(self.root)
        self.assertNotEqual(state["state"], "invalid", state.get("issues"))
        unit = state["units"][0]
        self.assertEqual(unit["runtime_status"], "completed")
        self.assertEqual(len(state["disclosures"]), 1)
        disclosure = state["disclosures"][0]
        self.assertEqual(disclosure["kind"], "pruned_review_pins")
        self.assertEqual(disclosure["count"], 1)
        self.assertFalse(disclosure["items_truncated"])
        self.assertEqual(disclosure["items"][0]["unit"], task)
        self.assertEqual(disclosure["items"][0]["review"], review_id)
        self.assertEqual(disclosure["items"][0]["tree"], tree)

        collected = []
        self.assertEqual(loop_receipts.receipt_issues(self.root, disclosures=collected), [])
        self.assertEqual(len(collected), 1)
        loop_receipts.require_task_exit(self.root, task)

        raw_state = json.loads((self.root / ".governance" / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        raw_unit = raw_state["flow_units"][0]
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_workflow._review_receipt(self.root, raw_unit, "G6", review_id)
        (self.root / "delivery.txt").write_text("staged\n", encoding="utf-8")
        self.git("add", "delivery.txt")
        import commit_review
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            commit_review.check(self.root, task)
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_workflow.gate_review(self.root, task, "G6", review_id)
        # The same object through a fresh authorize call still refuses after the history pass.
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_receipts.verify_attempt(self.root, raw_unit,
                                         raw_unit["gate_history"][-1], 0)

    def test_old_round_missing_latest_clean_only_discloses_in_health_scan(self):
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Review evidence",
                            acceptance="The review is verified")
        trees = []
        for index, (result, round_n) in enumerate((("NEEDS_CHANGE", 0), ("APPROVED", 1))):
            tree = _uncommitted_tree(self.root, f"staged{index}.txt", f"staged {index}\n")
            report = self.root / f"report{index}.md"
            report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **{result}**\n", encoding="utf-8")
            record = review_record.write_review_record(
                root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=round_n,
                reviewer="QA", result=result, report_path=report.name, bind_tree=tree)
            self.assertNotIn("error", record, record)
            trees.append(tree)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{trees[0]}", check=False)
        self.assertTrue(_delete_loose_object(self.root, trees[0]))
        state = governance_readers.loop_state(self.root)
        self.assertNotEqual(state["state"], "invalid", state.get("issues"))
        self.assertEqual(state["disclosures"], [])
        collected = []
        self.assertEqual(loop_receipts.receipt_issues(self.root, disclosures=collected), [])
        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0]["tree"], trees[0])

    def test_missing_tree_with_wrong_result_is_not_counted(self):
        task, tree, _review_id = self.completed_unit_with_missing_tree()
        path = self.root / ".governance" / "flow-unit-runtime.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["flow_units"][0]["gate_history"][-1]["result"] = "NEEDS_CHANGE"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        view = governance_readers.loop_state(self.root)
        self.assertEqual(view["state"], "invalid")
        self.assertEqual(view["disclosures"], [])
        collected = []
        issues = loop_receipts.receipt_issues(self.root, disclosures=collected)
        self.assertTrue(issues)
        self.assertEqual(collected, [])

    def test_open_unit_missing_tree_still_fails_both_paths(self):
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Open work",
                            acceptance="Not closed yet")
        tree = _uncommitted_tree(self.root, "staged.txt", "staged\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=0,
            reviewer="QA", result="NEEDS_CHANGE", report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        view = governance_readers.loop_state(self.root)
        self.assertEqual(view["state"], "invalid")
        self.assertEqual(view["disclosures"], [])
        self.assertTrue(loop_receipts.receipt_issues(self.root))

    def test_current_release_g9_missing_tree_still_refused(self):
        task = "REL-715"
        loop_workflow.start(self.root, unit_id=task, tier="middle", gate="G9",
                            goal="Release evidence", acceptance="Release verified",
                            release_version="1.0.0")
        tree = _uncommitted_tree(self.root, "rel.txt", "rel\n")
        report = self.root / "rel.md"
        report.write_text(f"Release 1.0.0 tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G9", round_n=0,
            reviewer="Release Reviewer", result="APPROVED", report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        self.assertEqual(loop_workflow.release_issues(self.root, task, "1.0.0"), [])
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        issues = loop_workflow.release_issues(self.root, task, "1.0.0")
        self.assertTrue(any("PRUNED" in issue for issue in issues), issues)

    def test_pending_release_reopen_refuses_missing_tree_and_leaves_state(self):
        import loop_alignment
        task = "REL-715"
        tree = self.git("rev-parse", "HEAD^{tree}").stdout.strip()
        loop_workflow.start(self.root, unit_id=task, task=task, tier="middle", gate="G9",
                            goal="Release evidence", acceptance="Release verified",
                            release_version="1.0.0")
        report = self.root / "rel.md"
        report.write_text(f"Release 1.0.0 tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G9", round_n=0,
            reviewer="Release Reviewer", result="APPROVED", report_path=report.name,
            bind_tree=tree, bind_files=["subject.txt"])
        self.assertNotIn("error", record, record)
        (self.root / "outside.txt").write_text("outside pins\n", encoding="utf-8")
        self.git("add", "outside.txt")
        self.git("commit", "-qm", "outside reviewed pins")
        reopened = loop_alignment.recheck(self.root, task)
        self.assertEqual((reopened["runtime_status"], reopened["gate_state"]["status"]),
                         ("dormant", "pending"))
        self.assertTrue(reopened["recheck"]["release_review_sha256"])
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        runtime = self.root / ".governance" / "flow-unit-runtime.json"
        before = runtime.read_bytes()
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_workflow.gate_review(self.root, task, "G9", record["review_id"])
        self.assertEqual(runtime.read_bytes(), before)
        raw_state = json.loads(runtime.read_text(encoding="utf-8"))
        unit = raw_state["flow_units"][0]
        with loop_receipts.receipt_purpose("history"):
            with self.assertRaisesRegex(ValueError, "PRUNED"):
                loop_receipts.verify_attempt(self.root, unit, unit["gate_history"][-1], 0)

    def test_context_manager_restores_and_explicit_authorize_wins(self):
        task, tree, review_id = self.completed_unit_with_missing_tree()
        raw_state = json.loads((self.root / ".governance" / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        unit = raw_state["flow_units"][0]
        item = unit["gate_history"][-1]
        self.assertEqual(loop_receipts.resolve_receipt_purpose(), "authorize")
        with loop_receipts.receipt_purpose("history") as context:
            self.assertEqual(loop_receipts.resolve_receipt_purpose(), "history")
            with self.assertRaisesRegex(ValueError, "PRUNED"):
                loop_receipts.verify_attempt(self.root, unit, item, 0, purpose="authorize")
            with self.assertRaisesRegex(ValueError, "PRUNED"):
                loop_receipts.verify_attempt(self.root, unit, item, 0, purpose="unknown-purpose")
            with loop_receipts.receipt_purpose("authorize"):
                self.assertEqual(loop_receipts.resolve_receipt_purpose(), "authorize")
            self.assertEqual(loop_receipts.resolve_receipt_purpose(), "history")
            loop_receipts.verify_attempt(self.root, unit, item, 0)
            self.assertEqual(len(context.disclosures), 1)
            with loop_receipts.receipt_purpose("history"):
                loop_receipts.verify_attempt(self.root, unit, item, 0)
            self.assertEqual(len(context.disclosures), 1)
        self.assertEqual(loop_receipts.resolve_receipt_purpose(), "authorize")
        with self.assertRaises(RuntimeError):
            with loop_receipts.receipt_purpose("history"):
                raise RuntimeError("boom")
        self.assertEqual(loop_receipts.resolve_receipt_purpose(), "authorize")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_receipts.verify_attempt(self.root, unit, item, 0)

    def test_loop_materials_check_uses_history_but_authorize_still_refuses(self):
        import loop_materials
        task, tree, review_id = self.completed_unit_with_missing_tree()
        checked = loop_materials.lookup(self.root, task, check=True)
        self.assertEqual(checked["state"], "ok", checked)
        self.assertFalse(checked.get("gate_issues"))
        raw_state = json.loads((self.root / ".governance" / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        unit = raw_state["flow_units"][0]
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_receipts.verify_attempt(self.root, unit, unit["gate_history"][-1], 0)


    def test_history_context_does_not_accept_wrong_gate_attempt(self):
        task, tree, review_id = self.completed_unit_with_missing_tree()
        raw_state = json.loads((self.root / ".governance" / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        unit = raw_state["flow_units"][0]
        item = unit["gate_history"][-1]
        with loop_receipts.receipt_purpose("history"):
            with self.assertRaisesRegex(ValueError, "review belongs to another attempt"):
                loop_receipts.verify_attempt(self.root, unit, item, 1)

    def test_health_cache_on_and_off_agree_on_pruned_history(self):
        task, tree, review_id = self.completed_unit_with_missing_tree()
        collected = []
        self.assertEqual(loop_receipts.receipt_issues(self.root, disclosures=collected), [])
        self.assertEqual(len(collected), 1)
        with governance_readers.health_snapshot():
            cached = []
            self.assertEqual(loop_receipts.receipt_issues(self.root, disclosures=cached), [])
        self.assertEqual(cached, collected)

    def _altered_missing_tree(self, machine, tree):
        original = machine.read_text(encoding="utf-8")
        altered = original.replace(f"- snapshot_tree: {tree}", f"- snapshot_tree: {'f' * 40}")
        self.assertNotEqual(altered, original)
        return altered

    def test_formal_receipt_normal_result_unchanged(self):
        task, tree, review_id, machine = self.completed_unit_with_present_tree()
        self.assertEqual(loop_receipts.receipt_issues(self.root), [])
        state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        self.assertEqual(state["disclosures"], [])

    def test_formal_receipt_uses_same_text_for_receipt_issues(self):
        task, tree, review_id, machine = self.completed_unit_with_present_tree()
        altered = self._altered_missing_tree(machine, tree)
        collected = []
        with self._second_read_returns(machine, altered) as reads:
            issues = loop_receipts.receipt_issues(self.root, disclosures=collected)
        self.assertEqual(issues, [])
        self.assertEqual(collected, [])
        self.assertEqual(len(reads), 1)

    def test_formal_receipt_uses_same_text_for_loop_state(self):
        task, tree, review_id, machine = self.completed_unit_with_present_tree()
        altered = self._altered_missing_tree(machine, tree)
        with self._second_read_returns(machine, altered) as reads:
            state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        self.assertEqual(state["disclosures"], [])
        self.assertEqual(len(reads), 1)

    def test_formal_receipt_uses_same_text_under_health_cache(self):
        task, tree, review_id, machine = self.completed_unit_with_present_tree()
        altered = self._altered_missing_tree(machine, tree)
        collected = []
        with governance_readers.health_snapshot():
            with self._second_read_returns(machine, altered) as reads:
                issues = loop_receipts.receipt_issues(self.root, disclosures=collected)
        self.assertEqual(issues, [])
        self.assertEqual(collected, [])
        self.assertEqual(len(reads), 1)

    def test_formal_receipt_uses_same_text_without_batch_objects(self):
        task, tree, review_id, machine = self.completed_unit_with_present_tree()
        altered = self._altered_missing_tree(machine, tree)
        collected = []
        with mock.patch.object(review_record, "PublishedReviewObjects",
                               side_effect=PermissionError("cannot resolve")):
            with self._second_read_returns(machine, altered) as reads:
                issues = loop_receipts.receipt_issues(self.root, disclosures=collected)
        self.assertEqual(issues, [])
        self.assertEqual(collected, [])
        self.assertEqual(len(reads), 1)

    def test_closed_unit_with_criterion_scope_revalidates_inside_history(self):
        from loop_revalidation import exit_issue, owner_for
        (self.root / "candidate.txt").write_text("candidate bytes\n", encoding="utf-8")
        contract = {
            "schema_version": 1, "release_version": "1.0.0", "goal_id": "parent",
            "artifact": "candidate.txt", "entrypoint": "/", "producer": "developer",
            "verifier": "qa", "criteria": {"c1": "Criterion one"},
        }
        (self.root / ".governance").mkdir(exist_ok=True)
        (self.root / ".governance" / "delivery-contract.json").write_text(
            json.dumps(contract), encoding="utf-8")
        loop_workflow.start(self.root, unit_id="parent", tier="middle", goal="Parent goal",
                            acceptance="Parent done", criteria={"c1": "Criterion one"})
        loop_workflow.start(self.root, unit_id="child", tier="inner", parent="parent",
                            scope=("c1",), goal="Child goal", acceptance="Child done")
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id="child", unit_id="child", gate_id="G6", round_n=0,
            reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree,
            bind_files=["candidate.txt"])
        self.assertNotIn("error", record, record)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        self.assertEqual(state["disclosures"][0]["count"], 1)
        raw_state = json.loads((self.root / ".governance" / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        child = next(unit for unit in raw_state["flow_units"] if unit["flow_unit_id"] == "child")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            exit_issue(self.root, child, owner_for(raw_state, child))
        with loop_receipts.receipt_purpose("history"):
            self.assertIsNone(exit_issue(self.root, child, owner_for(raw_state, child)))

    def test_closed_unit_with_valid_decision_revalidates_inside_history(self):
        from loop_revalidation import decision_view
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Review evidence",
                            acceptance="The review is verified")
        candidate = self.root / "candidate.txt"
        candidate.write_text("candidate bytes\n", encoding="utf-8")
        evidence = self.root / "evidence.md"
        evidence.write_text("decision evidence\n", encoding="utf-8")
        candidate_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
        evidence_sha = hashlib.sha256(evidence.read_bytes()).hexdigest()
        runtime = self.root / ".governance" / "flow-unit-runtime.json"
        raw = json.loads(runtime.read_text(encoding="utf-8"))
        raw["flow_units"][0]["learning"] = [{
            "unit": task, "id": "dec1", "kind": "decision", "observation": "obs",
            "action": "act", "validation": "val", "evidence": "evidence.md", "sha256": evidence_sha,
            "criteria": ["c1"], "candidate": "candidate.txt", "candidate_sha256": candidate_sha,
            "gate": "G6", "iteration": 0, "attempt": 0,
        }]
        runtime.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=0,
            reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree,
            bind_files=["candidate.txt"])
        self.assertNotIn("error", record, record)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        state = governance_readers.loop_state(self.root)
        self.assertEqual(state["state"], "ready", state.get("issues"))
        self.assertEqual(state["disclosures"][0]["count"], 1)
        raw = json.loads(runtime.read_text(encoding="utf-8"))
        unit = raw["flow_units"][0]
        entry = unit["learning"][0]
        outside = decision_view(self.root, unit, unit, entry)
        self.assertEqual(outside["status"], "stale")
        self.assertIn("PRUNED", outside["reason"])
        with loop_receipts.receipt_purpose("history"):
            inside = decision_view(self.root, unit, unit, entry)
        self.assertEqual(inside["status"], "passed")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            loop_receipts.verify_attempt(self.root, unit, unit["gate_history"][-1], 0)

    def _review_gate(self, task, unit_id, gate, result, round_n, filename, reviewer):
        tree = _uncommitted_tree(self.root, filename, filename + "\n")
        report = self.root / f"report-{task}-{round_n}.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **{result}**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=unit_id, gate_id=gate, round_n=round_n,
            reviewer=reviewer, result=result, report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        return tree

    def test_closed_dependency_missing_tree_revalidates_inside_history(self):
        from loop_workflow import _payload, _unfinished, runtime_path
        loop_workflow.start(self.root, unit_id="dep", task="FIX-715", tier="inner",
                            goal="Dep", acceptance="Dep done")
        dep_tree = self._review_gate("FIX-715", "dep", "G6", "APPROVED", 0,
                                     "dep.txt", "Code Reviewer")
        loop_workflow.start(self.root, unit_id="consumer", task="FIX-716", tier="inner",
                            goal="Consumer", acceptance="Consumer done", dependencies=["dep"])
        self._review_gate("FIX-716", "consumer", "G6", "APPROVED", 0,
                          "consumer.txt", "Code Reviewer")
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{dep_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, dep_tree))
        state = _payload(runtime_path(self.root))
        consumer = next(unit for unit in state["flow_units"] if unit["flow_unit_id"] == "consumer")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            _unfinished(self.root, state, consumer, children=True)
        with loop_receipts.receipt_purpose("history"):
            self.assertEqual(_unfinished(self.root, state, consumer, children=True), [])
        loop_receipts.require_task_exit(self.root, "FIX-716")

    def test_commit_review_checks_selected_earlier_g6_receipt(self):
        import commit_review
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id="tested", task=task, tier="inner", gate="G7",
                            goal="Validate the repair", acceptance="Replay succeeds")
        self._review_gate(task, "tested", "G7", "NEEDS_CHANGE", 0,
                          "test0.txt", "Test Reviewer")
        g6_tree = self._review_gate(task, "tested", "G6", "APPROVED", 1,
                                    "code1.txt", "Code Reviewer")
        self._review_gate(task, "tested", "G7", "APPROVED", 2,
                          "test2.txt", "Test Reviewer")
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{g6_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, g6_tree))
        (self.root / "delivery.txt").write_text("staged\n", encoding="utf-8")
        self.git("add", "delivery.txt")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            commit_review.check(self.root, task)

    def test_commit_review_checks_latest_non_g6_missing_tree_with_g6_clean(self):
        import commit_review
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id="tested", task=task, tier="inner", gate="G7",
                            goal="Validate the repair", acceptance="Replay succeeds")
        self._review_gate(task, "tested", "G7", "NEEDS_CHANGE", 0,
                          "test0.txt", "Test Reviewer")
        self._review_gate(task, "tested", "G6", "APPROVED", 1,
                          "code1.txt", "Code Reviewer")
        g7_tree = self._review_gate(task, "tested", "G7", "APPROVED", 2,
                                    "test2.txt", "Test Reviewer")
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{g7_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, g7_tree))
        (self.root / "delivery.txt").write_text("staged\n", encoding="utf-8")
        self.git("add", "delivery.txt")
        with self.assertRaisesRegex(ValueError, "PRUNED"):
            commit_review.check(self.root, task)


class BootstrapProjectionTests(_RepoCase):
    def test_budget_drops_disclosure_items_before_units_and_keeps_counts(self):
        items = [{"unit": f"U-{index}", "review": f"REVIEW-{index}", "tree": "a" * 40}
                 for index in range(100)]
        unit = {"flow_unit_id": "FIX-715", "runtime_status": "active", "next_action": "continue",
                "gate_id": "G6", "gate_status": "pending", "loop_count": 1}
        payload = {
            "loops": {
                "state": "ready",
                "units": [unit],
                "disclosures": [{"kind": "pruned_review_pins", "count": 100,
                                 "items": items, "items_truncated": False}],
                "review_pins": {"tree_pins": 100, "missing": 1, "complete": True},
            },
            "notes": [],
        }
        self.assertGreater(ba._payload_bytes(payload), ba.MAX_JSON_BYTES)
        trimmed = ba._enforce_projection_budget(payload)
        self.assertLessEqual(ba._payload_bytes(trimmed), ba.MAX_JSON_BYTES)
        disclosure = trimmed["loops"]["disclosures"][0]
        self.assertEqual(disclosure["count"], 100)
        self.assertTrue(disclosure["items_truncated"])
        self.assertEqual(disclosure["items"], [])
        self.assertEqual(trimmed["loops"]["review_pins"],
                         {"tree_pins": 100, "missing": 1, "complete": True})
        self.assertEqual(trimmed["loops"]["units"], [unit])
        self.assertTrue(any("disclosures" in note for note in trimmed["notes"]))

    def test_bootstrap_inventory_summary_keeps_budget_and_active_unit(self):
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Pin evidence",
                            acceptance="The review is verified")
        present = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        gov = self.root / ".governance"
        gov.mkdir(exist_ok=True)
        long_suffix = "a" * 90
        for index in range(50):
            (gov / f"review-present-{index:03d}-{long_suffix}.md").write_text(
                f"# Review Record (machine-written by review-record)\n\n"
                f"- snapshot_tree: {present}\n", encoding="utf-8")
        for index in range(50):
            missing = hashlib.sha256(f"missing-{index}".encode()).hexdigest()[:40]
            (gov / f"review-missing-{index:03d}-{long_suffix}.md").write_text(
                f"# Review Record (machine-written by review-record)\n\n"
                f"- snapshot_tree: {missing}\n", encoding="utf-8")
        inventory = review_record.review_pin_inventory(self.root)
        self.assertEqual((inventory["tree_pins"], inventory["present"], inventory["unprotected"],
                          inventory["missing"], inventory["complete"]), (100, 50, 50, 50, True))
        self.assertEqual((len(inventory["unprotected_records"]), len(inventory["missing_records"])),
                         (50, 50))
        (gov / "plan-tracker.md").write_text(
            "# 项目计划跟踪\n\n## 项目配置\n\n"
            "- **项目名称**: FIX-715 夹具\n- **Profile**: standard\n"
            "- **触发模式**: always-on\n- **操作权限模式**: default-confirm\n"
            f"- **工作流版本**: {_ACTIVE_VERSION}\n", encoding="utf-8")
        for name in ("risk-log.md", "decision-log.md"):
            (gov / name).write_text("", encoding="utf-8")
        args = ba.build_arg_parser().parse_args(
            ["--project-root", str(self.root), "--format", "json"])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            ba.cmd_governance_bootstrap(args)
        raw = buffer.getvalue().encode("utf-8")
        payload = json.loads(raw)
        self.assertLessEqual(ba._payload_bytes(payload), ba.MAX_JSON_BYTES)
        self.assertLessEqual(len(raw), ba.MAX_JSON_BYTES)
        pins = payload["loops"]["review_pins"]
        self.assertEqual((pins["tree_pins"], pins["present"], pins["unprotected"],
                          pins["missing"], pins["complete"]), (100, 50, 50, 50, True))
        self.assertNotIn("unprotected_records", pins)
        self.assertNotIn("missing_records", pins)
        units = payload["loops"]["units"]
        self.assertTrue(units)
        self.assertEqual(units[0]["flow_unit_id"], task)
        self.assertTrue(units[0].get("next_action"))
        self.assertEqual(len(review_record.review_pin_inventory(self.root)["unprotected_records"]), 50)
        self.assertEqual(len(review_record.review_pin_inventory(self.root)["missing_records"]), 50)

    def test_text_face_prints_disclosure_and_inventory_counts(self):
        payload = {
            "loops": {
                "state": "ready",
                "units": [],
                "disclosures": [{"kind": "pruned_review_pins", "count": 3,
                                 "items": [], "items_truncated": True}],
                "review_pins": {"records": 2, "tree_pins": 3, "present": 2, "protected": 2,
                                "unprotected": 0, "missing": 1, "complete": True},
            },
        }
        text = "\n".join(ba.format_loop_lines(payload["loops"]))
        self.assertIn("pruned review pins: 3", text)
        self.assertIn("tree_pins 3", text)
        self.assertIn("missing 1", text)

    def test_bootstrap_end_to_end_json_and_text(self):
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Pin evidence",
                            acceptance="The review is verified")
        tree = _uncommitted_tree(self.root, "staged.txt", "reviewed\n")
        report = self.root / "report.md"
        report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        record = review_record.write_review_record(
            root=self.root, task_id=task, unit_id=task, gate_id="G6", round_n=0,
            reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree)
        self.assertNotIn("error", record, record)
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, tree))
        (self.root / ".governance" / "plan-tracker.md").write_text(
            "# 项目计划跟踪\n\n## 项目配置\n\n"
            "- **项目名称**: FIX-715 夹具\n- **Profile**: standard\n"
            "- **触发模式**: always-on\n- **操作权限模式**: default-confirm\n"
            f"- **工作流版本**: {_ACTIVE_VERSION}\n", encoding="utf-8")
        for name in ("risk-log.md", "decision-log.md"):
            (self.root / ".governance" / name).write_text("", encoding="utf-8")
        args = ba.build_arg_parser().parse_args(
            ["--project-root", str(self.root), "--format", "json"])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            ba.cmd_governance_bootstrap(args)
        payload = json.loads(buffer.getvalue())
        self.assertNotEqual(payload["loops"]["state"], "invalid", payload["loops"].get("issues"))
        self.assertEqual(payload["loops"]["disclosures"][0]["count"], 1)
        self.assertEqual(payload["loops"]["review_pins"]["tree_pins"], 1)
        self.assertEqual(payload["loops"]["review_pins"]["missing"], 1)
        args = ba.build_arg_parser().parse_args(
            ["--project-root", str(self.root), "--format", "text"])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            ba.cmd_governance_bootstrap(args)
        text = buffer.getvalue()
        self.assertIn("pruned review pins: 1", text)
        self.assertIn("review pins:", text)


class Check30Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        ok, error = _make_repo(self.root)
        self.assertTrue(ok, error)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.addCleanup(review_record._reset_git_capability_cache)
        self.trees = {}
        self.build_fixture()

    def git(self, *args, check=True):
        return _git(self.root, *args, check=check)

    def build_fixture(self, *, prefix_bind=True):
        from checks import review_domain
        task = "FIX-715"
        loop_workflow.start(self.root, unit_id=task, tier="setup", gate="G2",
                            goal="Check 30 proof", acceptance="Verified")
        prefix_tree = _uncommitted_tree(self.root, "obs.txt", "obs\n")
        report = self.root / "obs.md"
        report.write_text(f"Observed tree {prefix_tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        prefix_binding = {"bind_tree": prefix_tree} if prefix_bind else {}
        record = review_record.write_review_record(
            root=self.root, task_id=task, round_n=0, result="APPROVED",
            report_path=report.name, reviewer="QA", record_only=True, unit_id=task,
            **prefix_binding)
        self.assertNotIn("error", record, record)
        self.prefix_tree = prefix_tree
        for gate, round_n in (("G2", 1), ("G3", 2), ("G4", 4)):
            tree = _uncommitted_tree(self.root, f"{gate}.txt", gate + "\n")
            report = self.root / f"{gate}.md"
            report.write_text(f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
            result = review_record.write_review_record(
                root=self.root, task_id=task, unit_id=task, gate_id=gate, round_n=round_n,
                reviewer="QA", result="APPROVED", report_path=report.name, bind_tree=tree)
            self.assertNotIn("error", result, result)
            self.trees[gate] = tree
        (self.gov / "plan-tracker.md").write_text(
            "# 项目计划跟踪\n\n## 任务表\n\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "|---|---|---|---|---|---|---|\n"
            "| P1 | FIX-715 | x | — | 1.0.0 | deliver | ✅ 完成 (2026-12-27) |\n",
            encoding="utf-8")
        self.review_domain = review_domain

    def closure(self):
        original = self.review_domain._sources

        class Sources(self.review_domain.ReviewSources):
            def governance_dir(self_inner):
                return self.gov

        self.review_domain._sources = Sources()
        try:
            return self.review_domain.check_review_closure()
        finally:
            self.review_domain._sources = original

    def test_missing_prefix_and_formal_trees_still_explain_the_gap(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        result = self.closure()
        self.assertEqual(result["verdict"], "WARN", result)
        self.assertTrue(any("verified consecutive gate approvals" in warning["reason"]
                            for warning in result["warnings"]), result["warnings"])
        formal_tree = self.trees["G2"]
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{formal_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, formal_tree))
        result = self.closure()
        self.assertEqual(result["verdict"], "WARN", result)
        self.assertTrue(any("verified consecutive gate approvals" in warning["reason"]
                            for warning in result["warnings"]), result["warnings"])

    def test_prefix_tree_tampering_or_duplicate_does_not_explain(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        machine = self.gov / "review-FIX-715-R0.md"
        original = machine.read_text(encoding="utf-8")
        machine.write_text(original.replace(f"- snapshot_tree: {self.prefix_tree}",
                                            f"- snapshot_tree: {'e' * 40}"), encoding="utf-8")
        result = self.closure()
        self.assertEqual(result["verdict"], "FAIL", result)
        self.assertTrue(any("round continuity broken" in violation["reason"]
                            for violation in result["violations"]), result["violations"])
        machine.write_text(original + f"- snapshot_tree: {self.prefix_tree}\n", encoding="utf-8")
        result = self.closure()
        self.assertEqual(result["verdict"], "FAIL", result)
        self.assertFalse(self.review_domain._prefix_tree_pin_matches_text(original, {"tree": None}))
        self.assertTrue(self.review_domain._prefix_tree_pin_matches_text(
            original, {"tree": self.prefix_tree}))

    def test_prefix_tree_field_parse_bypass_does_not_explain(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        machine = self.gov / "review-FIX-715-R0.md"
        original = machine.read_text(encoding="utf-8")
        tree_line = f"- snapshot_tree: {self.prefix_tree}\n"
        self.assertIn(tree_line, original)
        for name, altered in (
                ("double-space", original.replace(
                    tree_line, f"- snapshot_tree:  {self.prefix_tree}\n")),
                ("missing-field", original.replace(tree_line, "")),
                ("unique-empty", original.replace(tree_line, "- snapshot_tree:\n")),
                ("duplicate-different", original + f"- snapshot_tree: {'e' * 40}\n")):
            with self.subTest(name=name):
                machine.write_text(altered, encoding="utf-8")
                result = self.closure()
                self.assertEqual(result["verdict"], "FAIL", result)
                self.assertTrue(any("round continuity broken" in violation["reason"]
                                    for violation in result["violations"]), result["violations"])
        machine.write_text(original, encoding="utf-8")

    def test_prefix_legal_no_tree_record_still_explains_gap(self):
        original_root, original_gov, original_trees = self.root, self.gov, self.trees
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                ok, error = _make_repo(self.root)
                self.assertTrue(ok, error)
                self.gov = self.root / ".governance"
                self.gov.mkdir()
                self.trees = {}
                self.build_fixture(prefix_bind=False)
                machine = self.gov / "review-FIX-715-R0.md"
                self.assertNotIn("- snapshot_tree:", machine.read_text(encoding="utf-8"))
                result = self.closure()
                self.assertEqual(result["verdict"], "WARN", result)
                self.assertTrue(any("verified consecutive gate approvals" in warning["reason"]
                                    for warning in result["warnings"]), result["warnings"])
        finally:
            self.root, self.gov, self.trees = original_root, original_gov, original_trees

    def test_prefix_tree_field_whitespace_or_empty_duplicate_does_not_explain(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        machine = self.gov / "review-FIX-715-R0.md"
        original = machine.read_text(encoding="utf-8")
        for name, altered in (
                ("trailing-space", original.replace(
                    f"- snapshot_tree: {self.prefix_tree}",
                    f"- snapshot_tree: {self.prefix_tree} ")),
                ("empty-duplicate", original + "- snapshot_tree:\n")):
            with self.subTest(name=name):
                machine.write_text(altered, encoding="utf-8")
                result = self.closure()
                self.assertEqual(result["verdict"], "FAIL", result)
                self.assertTrue(any("round continuity broken" in violation["reason"]
                                    for violation in result["violations"]), result["violations"])
        machine.write_text(original, encoding="utf-8")

    def test_prefix_proof_uses_one_record_text(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        machine = self.gov / "review-FIX-715-R0.md"
        real_read_text = Path.read_text
        reads = []

        def counting(path, *args, **kwargs):
            if path == machine:
                reads.append(path)
            return real_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", counting):
            result = self.closure()
        self.assertEqual(result["verdict"], "WARN", result)
        self.assertEqual(len(reads), 1)

    def test_prefix_record_without_ledger_tree_cannot_explain(self):
        original_root, original_gov, original_trees = self.root, self.gov, self.trees
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                ok, error = _make_repo(self.root)
                self.assertTrue(ok, error)
                self.gov = self.root / ".governance"
                self.gov.mkdir()
                self.trees = {}
                self.build_fixture(prefix_bind=False)
                machine = self.gov / "review-FIX-715-R0.md"
                original = machine.read_text(encoding="utf-8")
                for name, field in (
                        ("malformed-field", f"- snapshot_tree:\t{'f' * 40}\n"),
                        ("valid-field", f"- snapshot_tree: {'f' * 40}\n")):
                    with self.subTest(name=name):
                        machine.write_text(original + field, encoding="utf-8")
                        result = self.closure()
                        self.assertEqual(result["verdict"], "FAIL", result)
                        self.assertTrue(any("round continuity broken" in violation["reason"]
                                            for violation in result["violations"]), result["violations"])
                machine.write_text(original, encoding="utf-8")
        finally:
            self.root, self.gov, self.trees = original_root, original_gov, original_trees

    def test_unclosed_unit_proof_still_refuses(self):
        self.git("update-ref", "-d", f"refs/governance/review-trees/tree-{self.prefix_tree}", check=False)
        self.assertTrue(_delete_loose_object(self.root, self.prefix_tree))
        path = self.gov / "flow-unit-runtime.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["flow_units"][0]["runtime_status"] = "active"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        result = self.closure()
        self.assertEqual(result["verdict"], "FAIL", result)
        self.assertTrue(any("round continuity broken" in violation["reason"]
                            for violation in result["violations"]), result["violations"])


class RegistryDeclarationTests(unittest.TestCase):
    def test_review_pins_command_is_declared(self):
        import registry
        self.assertIn("review-pins", registry.command_keys())
        spec = registry.command_spec("review-pins")
        self.assertEqual(spec.handler, "workflow_guard_bindings.cmd_review_pins")


if __name__ == "__main__":
    unittest.main()
