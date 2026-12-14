"""Check 7 must prove both contributions to a diverged pull request."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from checks import commit


@unittest.skipUnless(shutil.which("git"), "Git is required to verify merge topology")
class DivergedPullRequestTests(unittest.TestCase):
    title = "Merge pull request #17 from example/topic/docs"
    subject = "DOC-123: expand instructions"
    task = re.compile(r"^([A-Z]+-\d+)")
    original = b"heading\none\ntwo\nthree\nfour\nfive\nsix\nseven\n"
    first = original.replace(b"heading", b"new heading")
    incoming = original + b"new paragraph\n"
    merged = first + b"new paragraph\n"

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        env = patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "0",
            "GIT_AUTHOR_NAME": "Test", "GIT_COMMITTER_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        })
        env.start()
        cls.addClassCleanup(env.stop)
        for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                     "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            os.environ.pop(name, None)
        cls.git("init", "-q")
        cls.blobs = {}
        cls.base_tree = cls.tree(cls.original)
        cls.first_tree = cls.tree(cls.first)
        cls.incoming_tree = cls.tree(cls.incoming)
        cls.merged_tree = cls.tree(cls.merged)
        cls.base = cls.make_commit(cls.base_tree, "FIX-001: start")
        cls.left = cls.make_commit(cls.first_tree, "FIX-002: revise heading", cls.base)
        cls.right = cls.make_commit(cls.incoming_tree, cls.subject, cls.base)

    @classmethod
    def git(cls, *args, data=None):
        return subprocess.run(
            ["git", *args], cwd=cls.root, input=data, capture_output=True, check=True, timeout=15,
        ).stdout.strip().decode("ascii")

    @classmethod
    def tree(cls, content, *, name=b"guide.txt", mode=b"100644", extra=None):
        records = []
        for path, value in {name: content, **(extra or {})}.items():
            if value not in cls.blobs:
                cls.blobs[value] = cls.git("hash-object", "-w", "--stdin", data=value).encode("ascii")
            records.append(mode + b" blob " + cls.blobs[value] + b"\t" + path + b"\0")
        return cls.git("mktree", "-z", data=b"".join(records))

    @classmethod
    def make_commit(cls, tree, message, *parents):
        args = ["commit-tree", tree, "-m", message]
        for parent in parents:
            args.extend(["-p", parent])
        return cls.git(*args)

    def trace(self, tree, *, left=None, right=None, body=subject, title=title, extra=()):
        merge = self.make_commit(tree, title + "\n\n" + body, left or self.left, right or self.right, *extra)
        match = commit.github_merge_task_match(self.root, merge, title, self.task)
        return match.group(1) if match else None

    def test_separate_lines_of_one_file_can_be_verified_without_writing_objects(self):
        message = self.title + "\n\n\n  " + self.subject + "  \n\nMore details"
        merge = self.make_commit(self.merged_tree, message, self.left, self.right)
        self.git("update-ref", "HEAD", merge)
        before = self.git("count-objects", "-v")
        result = commit.check_commit_task_references(limit=1, product_root=self.root)
        self.assertEqual(result["commits"][0]["task_id"], "DOC-123")
        self.assertEqual(result["issues"], [])
        self.assertEqual(before, self.git("count-objects", "-v"))

    def test_disjoint_paths_keep_binary_data_and_exact_path_bytes(self):
        unusual = b"file-\xff\n "
        extra = {unusual: b"\0binary"}
        right = self.make_commit(self.tree(self.original, extra=extra), self.subject, self.base)
        self.assertEqual(self.trace(self.tree(self.first, extra=extra), right=right), "DOC-123")
        for path in (b"file-\xfe\n ", b"file-\xff\n"):
            with self.subTest(path=path):
                self.assertIsNone(self.trace(self.tree(self.first, extra={path: b"\0binary"}), right=right))

    def test_body_and_incoming_title_must_identify_the_same_tracked_task(self):
        for body in ("", "DOC-123: something else", "decoy\n" + self.subject):
            with self.subTest(body=body):
                self.assertIsNone(self.trace(self.merged_tree, body=body))
        untracked = self.make_commit(self.incoming_tree, "no task", self.base)
        self.assertIsNone(self.trace(self.merged_tree, right=untracked, body="no task"))
        self.assertIsNone(self.trace(self.merged_tree, title=self.title + "..bad"))

    def test_empty_or_unrelated_sides_and_multiple_incoming_commits_are_refused(self):
        empty_left = self.make_commit(self.base_tree, "FIX-003: empty", self.base)
        empty_right = self.make_commit(self.base_tree, self.subject, self.base)
        unrelated = self.make_commit(self.incoming_tree, self.subject)
        multiple = self.make_commit(self.incoming_tree, self.subject, empty_left)
        self.assertIsNone(self.trace(self.incoming_tree, left=empty_left))
        self.assertIsNone(self.trace(self.first_tree, right=empty_right))
        self.assertIsNone(self.trace(self.merged_tree, right=unrelated))
        self.assertIsNone(self.trace(self.merged_tree, right=multiple))
        self.assertIsNone(self.trace(self.merged_tree, extra=(empty_left,)))

    def test_injected_dropped_and_mode_changes_are_refused(self):
        for tree in (self.first_tree, self.incoming_tree, self.tree(self.merged + b"injected\n"),
                     self.tree(self.merged, extra={b"extra": b"untracked"}), self.tree(self.merged, mode=b"100755")):
            with self.subTest(tree=tree):
                self.assertIsNone(self.trace(tree))

    def test_injected_empty_subtree_is_not_invisible(self):
        empty = self.git("mktree", data=b"")
        merged = self.git("ls-tree", self.merged_tree).encode("ascii")
        bad = self.git("mktree", data=merged + b"\n040000 tree " + empty.encode() + b"\textra\n")
        self.assertIsNone(self.trace(bad))

    def test_matching_missing_blobs_are_not_evidence(self):
        missing = b"f" * len(self.base)

        def with_missing(tree):
            listing = self.git("ls-tree", tree).encode("ascii")
            return self.git("mktree", "--missing", data=listing + b"\n100644 blob " + missing + b"\tlost\n")

        right = self.make_commit(with_missing(self.incoming_tree), self.subject, self.base)
        self.assertIsNone(self.trace(with_missing(self.merged_tree), right=right))

    def test_verified_nonempty_subtree_is_preserved(self):
        def with_subtree(tree):
            listing = self.git("ls-tree", tree).encode("ascii")
            return self.git("mktree", data=listing + b"\n040000 tree " + self.base_tree.encode() + b"\tdocs\n")

        right = self.make_commit(with_subtree(self.base_tree), self.subject, self.base)
        self.assertEqual(self.trace(with_subtree(self.first_tree), right=right), "DOC-123")

    def test_conflicts_and_duplicate_edits_cannot_be_attributed(self):
        conflict = self.make_commit(self.tree(b"other " + self.incoming), self.subject, self.base)
        self.assertIsNone(self.trace(self.merged_tree, right=conflict))
        # Git can merge identical edits cleanly. Undoing either side must
        # nevertheless recover the other one, including its shared line.
        left = self.make_commit(self.tree(self.first.replace(b"four", b"FOUR")), "FIX-004: two edits", self.base)
        right = self.make_commit(self.merged_tree, self.subject, self.base)
        self.assertIsNone(self.trace(self.tree(self.merged.replace(b"four", b"FOUR")), left=left, right=right))

    def test_unavailable_or_malformed_git_evidence_is_refused(self):
        invalid = b":100644 100644 " + b"0" * len(self.base) + b" " + self.base.encode() + b" M\0name\0"
        for raw in (None, b"", b"broken\0name\0", b"bad\0", b"truncated", invalid):
            with self.subTest(raw=raw), patch.object(commit, "_git_bytes", return_value=raw):
                self.assertIsNone(self.trace(self.merged_tree))


if __name__ == "__main__":
    unittest.main()
