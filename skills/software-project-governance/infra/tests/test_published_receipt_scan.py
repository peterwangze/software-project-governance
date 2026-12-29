"""Historical receipt scans still verify each report, ledger binding and live release gate."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
for _path in (str(_HERE), str(_HERE.parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402
import loop_workflow
import review_record
from checks import loop_receipts
from tests.test_review_record import _git_query_counts, _prepare_review_repository


class PublishedReceiptScanTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.commit = _prepare_review_repository(self.root)
        self.tree = subprocess.check_output(
            ["git", "-C", str(self.root), "rev-parse", "HEAD^{tree}"],
            env=clean_git_env(), text=True).strip()

    def start(self, task, tier="inner", **kwargs):
        loop_workflow.start(self.root, unit_id=task, tier=tier, goal=task,
                            acceptance="Verify the signed report.", **kwargs)

    def review(self, task, attempt, verdict, version="", **kwargs):
        path = self.root / f"report-{task}-{attempt}.md"
        path.write_text(f"Checked {version} tree {self.tree}.\n**审查结论**: **{verdict}**\n", encoding="utf-8")
        result = review_record.write_review_record(
            task_id=task, round_n=attempt, result=verdict, report_path=path.name,
            bind_tree=self.tree, root=self.root, require_loop=True, **kwargs)
        self.assertNotIn("error", result, result)
        return path

    def test_rework_and_exit_share_objects_but_reread_each_report(self):
        self.start("FIX-701")
        first = self.review("FIX-701", 0, "NEEDS_CHANGE", reviewer="QA")
        second = self.review("FIX-701", 1, "APPROVED", reviewer="QA")
        with mock.patch.object(review_record, "_git_capture", wraps=review_record._git_capture) as git, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            self.assertEqual(loop_receipts.receipt_issues(self.root), [])
        self.assertEqual(_git_query_counts(git, output),
                         {"config": 3, "batch": 1, "tree": 0, "commit": 0,
                          "head": 0, "other": []})
        cat_calls = [c for c in git.call_args_list if c.args[1] == "cat-file"]
        self.assertEqual(len(cat_calls), 1)
        self.assertEqual(cat_calls[0].kwargs["input_bytes"].decode().splitlines(),
                         [self.commit + "^{commit}", self.tree])

        verify = review_record.PublishedReviewObjects.verify_record

        def change_next(objects, review, root, **kwargs):
            result = verify(objects, review, root, **kwargs)
            if review.name.endswith("R0.md"):
                second.write_bytes(b"changed during scan")
            return result

        with mock.patch.object(review_record.PublishedReviewObjects, "verify_record", change_next):
            issues = loop_receipts.receipt_issues(self.root)
        self.assertEqual(len(issues), 1, issues)
        self.assertIn("FIX-701 G6 #1: review evidence CONFLICT", issues[0])
        first.unlink()
        with mock.patch.object(review_record, "_git_capture", wraps=review_record._git_capture) as git, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            issues = loop_receipts.receipt_issues(self.root)
        self.assertIn("FIX-701 G6 #0: review evidence UNKNOWN", issues[0])
        self.assertIn("FIX-701 G6 #1: review evidence CONFLICT", issues[1])
        self.assertEqual(_git_query_counts(git, output),
                         {"config": 3, "batch": 1, "tree": 0, "commit": 0,
                          "head": 0, "other": []})
        self.assertEqual(len([c for c in git.call_args_list if c.args[1] == "cat-file"]), 1)

    def test_failed_or_incomplete_batch_uses_individual_verification(self):
        self.start("FIX-702")
        self.review("FIX-702", 0, "APPROVED", reviewer="QA")
        individual = review_record._git_capture
        for response in (None, {"returncode": 0, "stdout": (self.tree + " tree\n").encode(), "stderr": b""},
                         {"returncode": 0, "stdout": b"unexpected\nresponse\n", "stderr": b""}):
            with self.subTest(response=response):
                def git(root, *args, **kwargs):
                    if args and args[0] == "cat-file" and kwargs.get("input_bytes") and \
                            kwargs["input_bytes"].count(b"\n") > 1:
                        return response
                    return individual(root, *args, **kwargs)
                with mock.patch.object(review_record, "_git_capture", side_effect=git) as calls, \
                        mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as single:
                    self.assertEqual(loop_receipts.receipt_issues(self.root), [])
                self.assertEqual(_git_query_counts(calls, single),
                                 {"config": 3, "batch": 1, "tree": 1, "commit": 1,
                                  "head": 0, "other": []})
                batch_calls = [c for c in calls.call_args_list
                               if c.args[1] == "cat-file" and c.kwargs.get("input_bytes")
                               and c.kwargs["input_bytes"].count(b"\n") > 1]
                self.assertEqual(len(batch_calls), 1)
                self.assertEqual(batch_calls[0].kwargs["input_bytes"].decode().splitlines(),
                                 [self.commit + "^{commit}", self.tree])
                tree_calls = [c for c in calls.call_args_list
                              if c.args[1] == "cat-file" and c.kwargs.get("input_bytes")
                              and c.kwargs["input_bytes"].count(b"\n") == 1]
                self.assertEqual(len(tree_calls), 1)
                self.assertEqual(tree_calls[0].kwargs["input_bytes"].decode().splitlines(),
                                 [self.tree])
                commit_calls = [c for c in single.call_args_list
                                if c.args[1] == "rev-parse"
                                and any(isinstance(arg, str) and arg.endswith("^{commit}")
                                        for arg in c.args[2:])]
                self.assertEqual(len(commit_calls), 1)
                self.assertEqual(commit_calls[0].args[-1], self.commit + "^{commit}")
                self.assertFalse([c for c in single.call_args_list
                                  if c.args[1] == "rev-parse" and "HEAD" in c.args[2:]])
        with mock.patch.object(review_record, "PublishedReviewObjects", side_effect=PermissionError("cannot resolve")):
            self.assertEqual(loop_receipts.receipt_issues(self.root), [])

    def test_release_checks_historical_dependencies_and_live_release_binding(self):
        self.start("FIX-703")
        self.review("FIX-703", 0, "APPROVED", reviewer="QA", bind_files=["subject.txt"])
        self.start("REL-701", tier="middle", gate="G9", dependencies=["FIX-703"], release_version="1.0.0")
        self.review("REL-701", 0, "APPROVED", version="1.0.0", reviewer="Release Reviewer", bind_files=["subject.txt"])
        with mock.patch.object(review_record, "_git_capture", wraps=review_record._git_capture) as git, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            self.assertEqual(loop_workflow.release_issues(self.root, "REL-701", "1.0.0"), [])
        counts = _git_query_counts(git, output)
        self.assertEqual({key: counts[key] for key in ("config", "batch", "tree", "commit", "head")},
                         {"config": 4, "batch": 1, "tree": 1, "commit": 1, "head": 0})
        self.assertEqual([entry[:2] for entry in counts["other"]],
                         [("output", "ls-files"), ("output", "hash-object")])
        cat_calls = [c for c in git.call_args_list if c.args[1] == "cat-file"]
        batch_calls = [c for c in cat_calls if c.kwargs.get("input_bytes")
                       and c.kwargs["input_bytes"].count(b"\n") > 1]
        self.assertEqual(len(batch_calls), 1)
        (self.root / "subject.txt").write_bytes(b"worktree changed")
        self.assertEqual(loop_receipts.receipt_issues(self.root), [])
        issues = loop_workflow.release_issues(self.root, "REL-701", "1.0.0")
        self.assertTrue(any("CONFLICT" in issue for issue in issues), issues)

    def test_observation_only_scan_does_not_open_a_review_ledger_or_git(self):
        self.start("command", check_command=[sys.executable, "-c", "print('ok')"], expect_output="ok")
        loop_workflow.verify_command(self.root, "command")
        with mock.patch("authority_ledger.LedgerWriter", side_effect=AssertionError), \
             mock.patch.object(review_record, "_git_output", side_effect=AssertionError), \
             mock.patch.object(review_record, "_git_capture", side_effect=AssertionError):
            self.assertEqual(loop_receipts.receipt_issues(self.root), [])
