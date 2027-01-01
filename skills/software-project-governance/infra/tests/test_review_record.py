"""Tests for infra/review_record.py — Wiring A thin CLI (FIX-236.1, ADR-017 §3).

Covers: machine review-record persistence (review-{id}-R{n}.md + evidence-log
row), Check 30 parseability of machine-written rows, the review→unit/gate
registry mapping (missing → WARN skip, explicit → wired), best-effort
degradation when process_gate_result fails, and the NEEDS_CHANGE "复审必达"
structured fields (next_round=R{n+1}).

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_review_record.py -v
"""

import hashlib
import io
import os
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import review_record  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import verify_workflow as vw  # noqa: E402


def _prepare_review_repository(root):
    """Real FEAT-094 report bytes and Git revision, wholly inside the fixture.

    Verdict selection belongs to each test; this source report contains the
    reviewed object's findings without an unrelated preselected verdict.
    No trust-chain reader/writer or Git response is mocked.
    """
    root = Path(root)
    (root / ".governance").mkdir(exist_ok=True)
    empty_hooks = root / ".fixture-hooks"
    empty_hooks.mkdir()
    (root / ".gitignore").write_text(
        ".governance/\n.fixture-hooks/\nreport*.md\nreview-*.md\n", encoding="utf-8")
    (root / "subject.txt").write_text("Reviewed fixture revision.\n", encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "core.hooksPath=" + str(empty_hooks),
           "-c", "user.name=Review Fixture", "-c", "user.email=fixture@example.invalid",
           "-c", "commit.gpgsign=false"]
    for args in (("init", "--quiet"), ("add", "subject.txt", ".gitignore"),
                 ("commit", "--quiet", "-m", "Create reviewed fixture revision")):
        subprocess.run([*git, *args], env=clean_git_env(), check=True, capture_output=True)
    for name in ("report.md", "report-r1.md", "review-FIX-236-CODE-R0.md"):
        (root / name).write_text(
            "# Review source\n\nReviewed subject.txt at the fixture Git revision.\n"
            "The verdict-specific persistence and wiring are exercised by the caller.\n",
            encoding="utf-8")
    return subprocess.check_output([*git, "rev-parse", "HEAD"],
                                   env=clean_git_env(), text=True).strip()


def _git_query_counts(capture, output):
    """Classify exact Git calls across the capture/output execution boundaries."""
    counts = {"config": 0, "batch": 0, "tree": 0, "commit": 0, "head": 0, "other": []}
    for call in capture.call_args_list:
        args = call.args[1:]
        if args and args[0] == "config":
            counts["config"] += 1
        elif args and args[0] == "cat-file" and call.kwargs.get("input_bytes"):
            lines = call.kwargs["input_bytes"].decode("ascii", errors="replace").splitlines()
            if len(lines) > 1:
                counts["batch"] += 1
            elif len(lines) == 1:
                counts["tree"] += 1
            else:
                counts["other"].append(("capture", *args))
        else:
            counts["other"].append(("capture", *args))
    for call in output.call_args_list:
        args = call.args[1:]
        if args and args[0] == "config":
            counts["config"] += 1
        elif args and args[0] == "rev-parse" and any(
                isinstance(arg, str) and arg.endswith("^{commit}") for arg in args[1:]):
            counts["commit"] += 1
        elif args and args[0] == "rev-parse" and "HEAD" in args[1:]:
            counts["head"] += 1
        else:
            counts["other"].append(("output", *args))
    return counts


class PublishedObjectVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.commit = _prepare_review_repository(self.root)
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        self.report = self.root / "report.md"
        self.pinned = hashlib.sha256(self.report.read_bytes()).hexdigest()
        self.record = self.root / "review.md"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args],
                                       env=clean_git_env(), text=True).strip()

    def write_tree_review(self, tree, files, *, round_n=0, **options):
        self.report.write_text(f"Reviewed tree {tree}.\n**APPROVED**\n", encoding="utf-8")
        return review_record.write_review_record(
            root=self.root, task_id="FIX-523", round_n=round_n, result="APPROVED",
            report_path=self.report.name, reviewer="Code Reviewer", bind_files=files,
            bind_tree=tree, **options,
        )

    def test_conflicting_tree_and_file_refused_before_native_review_writes(self):
        from loop_workflow import start

        start(self.root, unit_id="FIX-523", tier="inner", goal="Check review assembly",
              acceptance="The approved staged tree can be consumed")
        (self.root / "subject.txt").write_bytes(b"staged revision\n")
        self.git("add", "--", "subject.txt")
        candidate = self.git("write-tree")
        (self.root / "subject.txt").write_bytes(b"later work in the same file\n")
        previous = self.write_tree_review(candidate, [], unit_id="FIX-523",
                                          record_only=True, require_loop=True)
        self.assertNotIn("error", previous)

        def governance_bytes():
            gov = self.root / ".governance"
            return {p.relative_to(gov): p.read_bytes() for p in gov.rglob("*")
                    if p.is_file() and not p.name.endswith(".lock")}

        before = governance_bytes()
        result = self.write_tree_review(candidate, ["subject.txt"], round_n=1, unit_id="FIX-523",
                                        gate_id="G6", require_loop=True)
        self.assertEqual(result.get("code"), "tree_binding", result)
        self.assertIn("file pin disagrees with reviewed tree at subject.txt", result["error"])
        self.assertEqual(governance_bytes(), before)
        self.assertEqual(self.git("write-tree"), candidate)

    def test_tree_and_matching_file_can_include_independent_evidence(self):
        tracked = "交付 [v1].txt"
        (self.root / tracked).write_bytes(b"reviewed\n")
        self.git("add", "--", tracked)
        candidate = self.git("write-tree")
        private = ".governance/observation.md"
        (self.root / private).write_bytes(b"private observation\n")
        (self.root / "notes.md").write_bytes(b"untracked observation\n")
        result = self.write_tree_review(candidate, [tracked, private, "notes.md"])
        self.assertNotIn("error", result)
        pins = {p["path"]: p["hash"] for p in result["trust"]["bindings"]}
        for name in (tracked, private, "notes.md"):
            self.assertEqual(pins[name], self.git("hash-object", "--", name))
        consumed = review_record.derive_review_facts(self.root, "FIX-523", [result["review_id"]])
        self.assertEqual(consumed["files_changed"], [tracked])
        self.assertEqual(consumed["review"]["conclusion"], "APPROVED")

    def test_conflicting_pins_leave_eligible_unit_dormant_then_valid_pins_admit_it(self):
        from loop_workflow import runtime_path, start
        from commit_review import check

        dependency, task = "FIX-701", "FIX-523"
        for unit, dependencies in ((dependency, []), (task, [dependency])):
            start(self.root, unit_id=unit, tier="inner", goal="Review " + unit,
                  acceptance="Reviewed code matches the candidate", dependencies=dependencies)
        predecessor_report = self.root / "predecessor.md"
        predecessor_report.write_text("Verified prerequisite.\n\n**APPROVED**\n", encoding="utf-8")
        completed = review_record.write_review_record(
            root=self.root, task_id=dependency, unit_id=dependency, gate_id="G6", round_n=0,
            require_loop=True, result="APPROVED", report_path=predecessor_report.name,
            reviewer="Code Reviewer",
        )
        self.assertNotIn("error", completed)
        runtime = runtime_path(self.root)

        def states():
            units = json.loads(runtime.read_text(encoding="utf-8"))["flow_units"]
            return {u["flow_unit_id"]: u["runtime_status"] for u in units}

        def governance_bytes():
            return {p.relative_to(runtime.parent): p.read_bytes() for p in runtime.parent.rglob("*")
                    if p.is_file() and not p.name.endswith(".lock")}

        self.assertEqual(states(), {dependency: "completed", task: "dormant"})
        subject = self.root / "subject.txt"
        subject.write_bytes(b"candidate\n")
        self.git("add", "--", subject.name)
        tree = self.git("write-tree")
        subject.write_bytes(b"other working revision\n")
        before = governance_bytes()
        options = {"unit_id": task, "gate_id": "G6", "require_loop": True}
        refused = self.write_tree_review(tree, [subject.name], **options)
        self.assertEqual(refused.get("code"), "tree_binding", refused)
        self.assertEqual(governance_bytes(), before)

        subject.write_bytes(b"candidate\n")
        aliases = [subject.name, subject.name, "./subject.txt", str(subject)]
        admitted = self.write_tree_review(tree, aliases, **options)
        self.assertNotIn("error", admitted)
        self.assertEqual(states()[task], "completed")
        self.assertEqual([pin["path"] for pin in admitted["trust"]["bindings"]], [subject.name])
        self.assertTrue(check(self.root, task))

    def test_file_only_duplicate_aliases_share_one_git_snapshot_and_receipt(self):
        subject = self.root / "subject.txt"
        subject.write_bytes(b"candidate\n")
        self.git("add", "--", subject.name)
        aliases = [subject.name, "./subject.txt", str(subject)]
        with mock.patch.object(review_record, "_file_binding", wraps=review_record._file_binding) as pin:
            result = review_record.write_review_record(
                root=self.root, task_id="FIX-523", round_n=0, result="APPROVED",
                report_path=self.report.name, reviewer="Code Reviewer", bind_files=aliases,
            )
        self.assertNotIn("error", result)
        pin.assert_called_once_with(self.root.resolve(), subject.name)
        facts = review_record.derive_review_facts(self.root, "FIX-523", [result["review_id"]])
        self.assertEqual(facts["review"]["conclusion"], "APPROVED")

    def test_existing_case_alias_uses_git_path_for_comparison_and_consumption(self):
        name = "Gültig/Src/Ångström.txt"
        alias = "GÜLTIG/SRC/ÅNGSTRÖM.TXT"
        subject = self.root / name
        subject.parent.mkdir(parents=True)
        subject.write_bytes(b"reviewed\n")
        alternate = self.root / alias
        same_entry = alternate.exists()
        names = [name]
        if not same_entry:
            self.git("config", "core.ignorecase", "false")
            alternate.parent.mkdir(parents=True, exist_ok=True)
            alternate.write_bytes(b"independent revision\n")
            self.assertFalse(subject.samefile(alternate))
            names.append(alias)
        self.git("add", "--", *names)
        tree = self.git("write-tree")
        if same_entry:
            # The working directory's preserved case can differ from Git's index.
            subject.rename(subject.with_name("ÅNGSTRÖM.txt"))
        reviewed_bytes = alternate.read_bytes()
        alternate.write_bytes(b"later work\n")
        result = self.write_tree_review(tree, [alias])
        self.assertEqual(result.get("code"), "tree_binding", result)
        self.assertIn(names[-1], result["error"])
        alternate.write_bytes(reviewed_bytes)
        mixed = self.write_tree_review(tree, [name, alias])
        self.assertNotIn("error", mixed)
        self.assertEqual([p["path"] for p in mixed["trust"]["bindings"]], names)
        facts = review_record.derive_review_facts(self.root, "FIX-523", [mixed["review_id"]])
        self.assertCountEqual(facts["files_changed"], names)
        file_only = review_record.write_review_record(
            root=self.root, task_id="FIX-523", round_n=1, result="APPROVED", reviewer="Code Reviewer",
            report_path=self.report.name, bind_files=[alias],
        )
        self.assertNotIn("error", file_only)
        self.assertEqual([p["path"] for p in file_only["trust"]["bindings"]], [names[-1]])
        if same_entry:
            facts = review_record.derive_review_facts(self.root, "FIX-523", [file_only["review_id"]])
            self.assertEqual(facts["files_changed"], [name])
        else:
            # One of two distinct staged files has no review in this receipt.
            with self.assertRaisesRegex(ValueError, "unreviewed change: " + name):
                review_record.derive_review_facts(self.root, "FIX-523", [file_only["review_id"]])

    def test_case_sensitive_entries_and_hardlinks_keep_distinct_git_names(self):
        directory = self.root / "sensitive"
        directory.mkdir()
        first = directory / "Alpha.txt"
        second = directory / "ALPHA.TXT"
        first.write_bytes(b"first\n")
        if second.exists() and os.name == "nt":
            first.unlink()  # NTFS enables case-sensitive lookup on an empty directory.
            subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(directory), "enable"],
                           capture_output=True, timeout=10)
            first.write_bytes(b"first\n")
        if second.exists():
            self.skipTest("the temporary host cannot create case-distinct entries")
        second.write_bytes(b"second\n")
        linked = directory / "alpha.TXT"
        os.link(first, linked)
        private = directory / "aLPHA.txt"
        os.link(first, private)
        self.git("config", "core.ignorecase", "false")
        names = [p.relative_to(self.root).as_posix() for p in (first, second, linked, private)]
        self.git("add", "--", *names[:3])
        tree = self.git("write-tree")
        reviewed = self.write_tree_review(tree, names)
        self.assertNotIn("error", reviewed)
        pins = {p["path"]: p["hash"] for p in reviewed["trust"]["bindings"]}
        self.assertEqual(list(pins), names)
        self.assertEqual(pins[names[0]], pins[names[2]])
        self.assertNotEqual(pins[names[0]], pins[names[1]])
        self.assertEqual(pins[names[0]], pins[names[3]])
        facts = review_record.derive_review_facts(self.root, "FIX-523", [reviewed["review_id"]])
        self.assertEqual(set(facts["files_changed"]), set(names[:3]))
        self.git("-c", "user.name=Review Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "core.hooksPath=" + str(self.root / ".fixture-hooks"), "commit", "-qm", "case-distinct files")
        self.git("rm", "--cached", "--", names[0])
        deleted = self.git("write-tree")
        independent = self.write_tree_review(deleted, [names[3]], round_n=1)
        self.assertNotIn("error", independent)
        self.assertEqual(independent["trust"]["bindings"][0]["path"], names[3])
        facts = review_record.derive_review_facts(self.root, "FIX-523", [independent["review_id"]])
        self.assertEqual(facts["files_changed"], [names[0]])

    def test_tree_file_mode_conflict_and_deletion_semantics(self):
        self.git("config", "core.filemode", "false")
        self.git("update-index", "--chmod=+x", "--", "subject.txt")
        executable = self.git("write-tree")
        self.git("update-index", "--chmod=-x", "--", "subject.txt")
        mode_conflict = self.write_tree_review(executable, ["subject.txt"])
        self.assertEqual(mode_conflict.get("code"), "tree_binding", mode_conflict)

        self.git("rm", "--cached", "--", "subject.txt")
        deleted = self.git("write-tree")
        retained_bytes = self.write_tree_review(deleted, ["subject.txt"])
        self.assertEqual(retained_bytes.get("code"), "tree_binding", retained_bytes)
        (self.root / "subject.txt").unlink()
        misspelled = self.write_tree_review(deleted, ["SUBJECT.TXT"])
        self.assertEqual(misspelled.get("code"), "tree_binding", misspelled)
        self.assertIn("exact Git path", misspelled["error"])
        matched = self.write_tree_review(deleted, ["subject.txt"])
        self.assertNotIn("error", matched)
        self.assertEqual(matched["trust"]["bindings"], [
            {"path": "subject.txt", "mode": "000000", "hash": "0" * len(deleted)},
        ])

    def test_retained_case_variant_of_deletion_and_candidate_case_rename(self):
        tracked = self.root / "subject.txt"
        renamed = self.root / "SUBJECT.TXT"
        same_entry = renamed.exists()
        self.git("config", "core.ignorecase", "false")
        self.git("rm", "--cached", "--", tracked.name)
        deleted = self.git("write-tree")
        tracked.rename(renamed)
        if same_entry:
            for spelling in (tracked.name, renamed.name):
                result = self.write_tree_review(deleted, [spelling])
                self.assertEqual(result.get("code"), "tree_binding", result)
                self.assertIn("file pin disagrees with reviewed tree at subject.txt", result["error"])
        else:
            self.assertFalse(tracked.exists())
            deletion = self.write_tree_review(deleted, [tracked.name, renamed.name])
            self.assertNotIn("error", deletion)
            pins = {p["path"]: p for p in deletion["trust"]["bindings"]}
            self.assertEqual(pins[tracked.name]["mode"], "000000")
            self.assertEqual(pins[renamed.name]["hash"], self.git("hash-object", "--", renamed.name))
            facts = review_record.derive_review_facts(self.root, "FIX-523", [deletion["review_id"]])
            self.assertEqual(facts["files_changed"], [tracked.name])
        self.git("add", "--", renamed.name)
        if same_entry:
            # An index-only match must not displace the frozen tree's deletion.
            self.assertIn("file pin disagrees", self.write_tree_review(deleted, [renamed.name])["error"])
        else:
            with self.assertRaisesRegex(ValueError, "file pin disagrees with reviewed tree at SUBJECT.TXT"):
                review_record.derive_review_facts(self.root, "FIX-523", [deletion["review_id"]])
        # The new candidate actually contains the rename and takes precedence over HEAD.
        new_tree = self.git("write-tree")
        accepted = self.write_tree_review(new_tree, [tracked.name, renamed.name], round_n=1)
        self.assertNotIn("error", accepted)
        expected = [renamed.name] if same_entry else [tracked.name, renamed.name]
        self.assertEqual([p["path"] for p in accepted["trust"]["bindings"]], expected)
        facts = review_record.derive_review_facts(self.root, "FIX-523", [accepted["review_id"]])
        self.assertEqual(facts["review"]["conclusion"], "APPROVED")

    def test_ownership_read_errors_are_distinct_from_an_empty_lookup(self):
        from loop_workflow import start

        task = "FIX-523"
        start(self.root, unit_id=task, tier="inner", goal="Verify receipt",
              acceptance="Failed lookups do not change the receipt or gate")
        subject = self.root / "subject.txt"
        subject.write_bytes(b"candidate\n")
        self.git("add", "--", subject.name)
        tree = self.git("write-tree")
        gov = self.root / ".governance"
        index = self.root / ".git" / "index"
        original_index = index.read_bytes()

        def governance_bytes():
            return {p.relative_to(gov): p.read_bytes() for p in gov.rglob("*")
                    if p.is_file() and not p.name.endswith(".lock")}

        before = governance_bytes()
        options = {"unit_id": task, "gate_id": "G6", "require_loop": True}
        damaged_index = b"invalid disposable test index"
        index.write_bytes(damaged_index)
        result = self.write_tree_review(tree, [subject.name], **options)
        self.assertEqual(result.get("code"), "tree_binding", result)
        self.assertIn("Git could not read binding names", result["error"])
        self.assertEqual(index.read_bytes(), damaged_index)
        self.assertEqual(governance_bytes(), before)

        index.write_bytes(original_index)
        real_listdir = os.listdir

        def deny_enumeration(path):
            if Path(path) == self.root:
                raise PermissionError("directory listing denied")
            return real_listdir(path)

        with mock.patch.object(os, "listdir", side_effect=deny_enumeration):
            result = self.write_tree_review(tree, [subject.name], **options)
        self.assertEqual(result.get("code"), "tree_binding", result)
        self.assertIn("directory listing denied", result["error"])
        self.assertEqual(governance_bytes(), before)
        self.assertEqual(index.read_bytes(), original_index)
        untracked = self.root / "untracked-note.md"
        untracked.write_bytes(b"independent evidence")
        accepted = self.write_tree_review(tree, [subject.name, untracked.name], **options)
        self.assertNotIn("error", accepted)
        self.assertTrue(accepted["wiring"]["wired"])

    def test_snapshot_outside_git_keeps_unavailable_revision_and_local_file_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            host = Path(folder)
            (host / "note.txt").write_bytes(b"local evidence")
            snapshot = review_record.snapshot_binding(host, ["note.txt", "./note.txt"])
            self.assertEqual(snapshot["commit"], "git:unavailable")
            self.assertEqual(snapshot["worktree"], "unavailable")
            self.assertEqual([v["path"] for v in snapshot["bindings"]], ["note.txt"])
            self.assertEqual(snapshot["bindings"][0]["hash"], self.git("hash-object", str(host / "note.txt")))

    def record_pins(self, commit, tree, report_hash):
        lines = ["# Test review", "- report: report.md"]
        for key, value in (("report_sha256", report_hash), ("snapshot_commit", commit),
                           ("snapshot_tree", tree)):
            if value is not None:
                lines.append(f"- {key}: {value}")
        self.record.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [{"commit": commit, "tree": tree}]

    def assert_face(self, objects, verdict):
        individual = review_record.verify_review_trust(self.record, self.root, current_worktree=False)
        self.assertEqual(individual["verdict"], verdict)
        self.assertEqual(objects.verify(self.record, self.root), individual)

    def test_seven_original_controls_keep_the_full_trust_result(self):
        for name, commit, tree, report_hash, expected in [
            ("valid", self.commit, self.tree, self.pinned, "CLEAN"),
            ("missing commit", "f"*40, self.tree, self.pinned, "CONFLICT"),
            ("Git unavailable", self.commit, self.tree, self.pinned, "UNKNOWN"),
            ("report changed", self.commit, self.tree, "0"*64, "CONFLICT"),
            ("commit used as tree", self.commit, self.commit, self.pinned, "CONFLICT"),
            ("missing tree", self.commit, "f"*40, self.pinned, "PRUNED"),
            ("legacy unpinned", None, None, None, "UNPINNED"),
        ]:
            with self.subTest(name=name):
                original_path = os.environ["PATH"]
                try:
                    if name == "Git unavailable":
                        os.environ["PATH"] = str(self.root)
                    pins = self.record_pins(commit, tree, report_hash)
                    self.assert_face(review_record.PublishedReviewObjects(self.root, pins), expected)
                finally:
                    os.environ["PATH"] = original_path

    def test_native_loop_state_queries_objects_once_and_reopens_changed_evidence(self):
        import governance_readers
        import loop_workflow

        reports = []
        for task in ("FIX-701", "FIX-702"):
            loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Review " + task,
                                acceptance="The stored report matches the reviewed revision.")
            path = self.root / (task + ".md")
            path.write_text(f"Inspected tree {self.tree}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
            reports.append(path)
            result = review_record.write_review_record(
                task_id=task, round_n=0, result="APPROVED", report_path=path.name,
                bind_tree=self.tree, reviewer="independent QA", root=self.root, require_loop=True)
            self.assertNotIn("error", result)
        with mock.patch.object(review_record, "_git_capture", wraps=review_record._git_capture) as git, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            valid = governance_readers.loop_state(self.root)
        self.assertEqual(valid["state"], "ready", valid.get("issues"))
        counts = _git_query_counts(git, output)
        self.assertEqual(counts, {"config": 3, "batch": 1, "tree": 0, "commit": 0,
                                  "head": 0, "other": []})
        cat_calls = [call for call in git.call_args_list if call.args[1] == "cat-file"]
        self.assertEqual(len(cat_calls), 1)
        self.assertEqual(cat_calls[0].kwargs["input_bytes"].decode().splitlines(),
                         [self.commit + "^{commit}", self.tree])
        reports[0].write_bytes(b"changed after publication")
        second = governance_readers.loop_state(self.root)
        self.assertEqual(second["state"], "invalid")
        self.assertEqual([row["gate_status"] for row in second["units"]], ["unverified", "passed"])

    def test_missing_commit_probes_current_head_and_valid_reports_are_reread(self):
        pins = self.record_pins("f"*40, self.tree, self.pinned)
        objects = review_record.PublishedReviewObjects(self.root, pins)
        self.assert_face(objects, "CONFLICT")
        self.git("symbolic-ref", "HEAD", "refs/heads/new-unborn-branch")
        self.assert_face(objects, "UNKNOWN")
        pins = self.record_pins(self.commit, self.tree, self.pinned)
        objects = review_record.PublishedReviewObjects(self.root, pins)
        self.assert_face(objects, "CLEAN")
        self.report.write_bytes(b"rewritten after the first read")
        self.assert_face(objects, "CONFLICT")

    def test_tag_peeling_and_incomplete_batch_use_individual_git_checks(self):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "tag.gpgSign=false", "tag", "-a", "review-tag", "-m", "annotated pin")
        tag = self.git("rev-parse", "refs/tags/review-tag")
        pins = self.record_pins(tag, self.tree, self.pinned)
        self.assert_face(review_record.PublishedReviewObjects(self.root, pins), "CONFLICT")
        pins = self.record_pins(self.commit, self.tree, self.pinned)
        individual = review_record._git_capture

        def truncated(root, *args, **kwargs):
            if args and args[0] == "cat-file" and kwargs.get("input_bytes") and \
                    kwargs["input_bytes"].count(b"\n") > 1:
                return {"returncode": 0, "stdout": b"truncated\n", "stderr": b""}
            return individual(root, *args, **kwargs)

        with mock.patch.object(review_record, "_git_capture", side_effect=truncated) as capture, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            objects = review_record.PublishedReviewObjects(self.root, pins)
            face = objects.verify(self.record, self.root)
        self.assertEqual(face["verdict"], "CLEAN")
        self.assertEqual(_git_query_counts(capture, output),
                         {"config": 3, "batch": 1, "tree": 1, "commit": 1,
                          "head": 0, "other": []})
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
        self.assertEqual(face, review_record.verify_review_trust(
            self.record, self.root, current_worktree=False))

    def test_bulk_read_is_scoped_to_its_repo_and_untracked_bindings_remain_live(self):
        pins = self.record_pins(self.commit, self.tree, self.pinned)
        with mock.patch.object(review_record, "_git_capture", wraps=review_record._git_capture) as git, \
                mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as output:
            objects = review_record.PublishedReviewObjects(self.root, pins * 3)
            self.assertEqual(objects.verify(self.record, self.root)["verdict"], "CLEAN")
        self.assertEqual(_git_query_counts(git, output),
                         {"config": 3, "batch": 1, "tree": 0, "commit": 0,
                          "head": 0, "other": []})
        cat_calls = [call for call in git.call_args_list if call.args[1] == "cat-file"]
        self.assertEqual(len(cat_calls), 1)
        self.assertEqual(cat_calls[0].kwargs["input_bytes"].decode().splitlines(),
                         [self.commit + "^{commit}", self.tree])
        with tempfile.TemporaryDirectory() as other:
            root = Path(other)
            (root / "report.md").write_bytes(self.report.read_bytes())
            subprocess.run(["git", "-C", str(root), "init", "--quiet"],
                           env=clean_git_env(), check=True)
            individual = review_record.verify_review_trust(self.record, root, current_worktree=False)
            self.assertEqual(individual["verdict"], "UNKNOWN")
            self.assertEqual(objects.verify(self.record, root), individual)
        subject = self.root / "untracked-subject"
        subject.write_bytes(b"observed")
        blob = self.git("hash-object", "--", subject.name)
        with self.record.open("a", encoding="utf-8") as out:
            out.write(f"- snapshot_bind: {subject.name}={blob}\n")
        self.assertEqual(review_record.verify_review_trust(self.record, self.root)["verdict"], "CLEAN")
        subject.write_bytes(b"new revision")
        self.assertEqual(review_record.verify_review_trust(self.record, self.root)["verdict"], "CONFLICT")
        self.assert_face(objects, "CLEAN")


class ReviewRecordPersistenceTests(unittest.TestCase):
    """Machine-written review records: file + evidence row + Check 30 parseability."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="rr_")
        self.root = Path(self.tmpdir)
        (self.root / ".governance").mkdir()
        self.reviewed_commit = _prepare_review_repository(self.root)

    def _write(self, **overrides):
        kwargs = {
            "task_id": "FIX-236",
            "round_n": 0,
            "result": "APPROVED",
            "report_path": str(self.root / "report.md"),
            "reviewer": "Code Reviewer Noether",
            "root": self.root,
        }
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)



    def test_scoped_approval_uses_the_current_report_outside_list_examples(self):
        from loop_workflow import start

        task = "FIX-236"
        start(self.root, unit_id=task, tier="inner", goal="Review the artifact",
              acceptance="Verify only the current verdict")
        report = self.root / "report.md"
        options = dict(unit_id=task, gate_id="G6", require_loop=True, bind_files=["subject.txt"])
        evidence = self.root / ".governance"

        def snapshot():
            return {p.name: p.read_bytes() for p in evidence.rglob("*")
                    if p.is_file() and not p.name.endswith(".lock")}

        bad_reports = (
            "# Reader example\nText describing **APPROVED**.\n",
            "10. Input demonstration\r\n\r\n    ```sh\r\n    **APPROVED**\r\n    ```\r\n",
            "10. Input demonstration\r\n\r\n    ~~~text\r\n    审查结论：APPROVED\r\n    ~~~\r\n",
            "10. Input demonstration\r\nThe same example continues here.\r\n\r\n"
            "    ```sh\r\n    **APPROVED**\r\n    ```\r\n",
            "10. Outer list\n    - Nested example\nThe same example continues here.\n\n"
            "      ~~~text\n      审查结论：APPROVED\n      ~~~\n",
            "10. > Previous round example\r\n    ===\r\nThe quote continues here.\r\n\r\n"
            "    ~~~text\r\n    审查结论：APPROVED\r\n    ~~~\r\n",
            "审查裁决：**APPROVED**_UNKNOWN\n",
            "结论：APPROVED\n裁决：NEEDS_CHANGE\n",
        )
        before = snapshot()
        for text in bad_reports:
            with self.subTest(report=text):
                report.write_bytes(text.encode("utf-8"))
                refused = self._write(**options)
                self.assertEqual(refused["code"], "review_verdict")
                self.assertIn("审查结论：APPROVED", refused["remedy"])
                self.assertEqual(snapshot(), before)

        report.write_text("10. Previous round command\nThe example continues on this line.\n\n"
                          "    ~~~text\n    审查结论：NEEDS_CHANGE\n\n结论：APPROVED\n", encoding="utf-8")
        accepted = self._write(**options)
        self.assertNotIn("error", accepted)
        self.assertTrue(accepted["artifacts"]["gate_applied"])
        self.assertEqual(accepted["wiring"]["decision"], "exit")
        self.assertEqual(accepted["artifacts"]["evidence_id"], accepted["review_id"])
        self.assertIn("loop status", accepted["notes"][0])

    def test_quoted_setext_requires_the_open_paragraph_quote_markers(self):
        tail = ("The explanation continues here.\n\n"
                "    ~~~text\n    审查结论：NEEDS_CHANGE\n    ~~~\n\n"
                "结论：APPROVED\n")
        for beginning, expected in (
            ("10. > Earlier review\n    ===\n", {"APPROVED"}),
            ("10. > > Earlier review\n    > More detail\n    ===\n", {"APPROVED"}),
            ("10. > Heading\n    > ===\n", {"APPROVED", "NEEDS_CHANGE"}),
            ("10. Heading\n    ===\n", {"APPROVED", "NEEDS_CHANGE"}),
            ("10. > Earlier review\n    ---\n", {"APPROVED", "NEEDS_CHANGE"}),
        ):
            with self.subTest(beginning=beginning):
                self.assertEqual(review_record._registration_verdict_tokens(beginning + tail), expected)

    def test_english_conclusion_binds_and_rereads_the_native_gate(self):
        from loop_workflow import start

        cli = [sys.executable, "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py")]
        report = self.root / "report.md"
        (self.root / "subject.txt").write_text("Staged artifact under review.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "subject.txt"],
                       env=clean_git_env(), check=True, capture_output=True)

        def options(task):
            start(self.root, unit_id=task, tier="inner", goal="Review the artifact",
                  acceptance="Use the current report's English conclusion")
            return ["review-record", "--task", task, "--reviewer", "Code Reviewer Noether",
                    "--report", report.name, "--result", "APPROVED", "--unit", task,
                    "--gate", "G6", "--bind-file", "subject.txt"]

        for number, rejected in enumerate((
                "An inline example is Conclusion: APPROVED.\n",
                "> Conclusion: APPROVED\n",
                "```text\nConclusion: APPROVED\n```\n",
                "conclusion: APPROVED\n",
                "Conclusion: APPROVED | NEEDS_CHANGE\n",
                "Conclusion: NEEDS_CHANGE\n审查结论：APPROVED\n",
                "Conclusion: APPROVED | NEEDS_CHANGE\n审查结论：APPROVED\n"), 300):
            with self.subTest(report=rejected):
                report.write_text(rejected, encoding="utf-8")
                refused = subprocess.run(
                    [*cli, *options(f"FIX-{number}")], cwd=self.root, capture_output=True,
                    encoding="utf-8", timeout=30)
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertEqual(json.loads(refused.stdout)["code"], "review_verdict")

        task = "FIX-236"
        report.write_text(
            "# Prior example\n\n```text\n**NEEDS_CHANGE**\n"
            "Conclusion: BLOCKED\n```\n\nConclusion: APPROVED\n",
            encoding="utf-8")
        registered = subprocess.run(
            [*cli, *options(task)], cwd=self.root, capture_output=True,
            encoding="utf-8", timeout=30)
        self.assertEqual(registered.returncode, 0, registered.stdout + registered.stderr)
        result = json.loads(registered.stdout)
        self.assertTrue(result["artifacts"]["gate_applied"])
        self.assertEqual(result["wiring"]["decision"], "exit")

        reread = subprocess.run(
            [*cli, "loop", "status", "--unit", task, "--json"], cwd=self.root,
            capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(reread.returncode, 0, reread.stdout + reread.stderr)
        unit = json.loads(reread.stdout)
        self.assertEqual(unit["runtime_status"], "completed", unit)
        self.assertEqual(unit["gate_status"], "passed", unit)
        self.assertIn(Path(result["review_file"]).name, unit["evidence_refs"])
        facts = review_record.derive_review_facts(self.root, task, [result["review_id"]])
        self.assertEqual(facts["review"]["conclusion"], "APPROVED")

    def test_english_conclusion_uses_existing_value_syntax(self):
        for declaration, expected in (
                ("Conclusion: NEEDS_CHANGE", {"NEEDS_CHANGE"}),
                ("Conclusion ： **APPROVED_WITH_NOTES**", {"APPROVED_WITH_NOTES"}),
                ("Conclusion:\tBLOCKED\n裁决：BLOCKED", {"BLOCKED"})):
            with self.subTest(declaration=declaration):
                self.assertEqual(review_record._registration_verdict_tokens(declaration), expected)

    def test_saved_report_text_keeps_legacy_compatibility(self):
        history = "A report recorded a completed check.\n裁决：NEEDS_CHANGE\n"
        self.assertEqual(review_record._report_verdict_tokens(history), set())
        new = "结论：APPROVED\n\n~~~text\n审查结论：NEEDS_CHANGE\n~~~\n"
        self.assertEqual(review_record._registration_verdict_tokens(new), {"APPROVED"})
        self.assertEqual(review_record._report_verdict_tokens(new), {"APPROVED", "NEEDS_CHANGE"})
        conflict = new + "审查裁决：BLOCKED\n"
        self.assertEqual(review_record._report_verdict_tokens(conflict), {"NEEDS_CHANGE"})
        # Historically this English line was not a declaration, so it did
        # not suppress the single established Chinese declaration.
        self.assertEqual(review_record._report_verdict_tokens(new + "Conclusion: BLOCKED\n"),
                         {"APPROVED", "NEEDS_CHANGE"})

    def test_awaiting_user_invalid_inputs_do_not_create_a_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.md"
            report.write_text("Waiting for a real decision.\n", encoding="utf-8")
            for invalid in ("true", 1, 0, None):
                with self.subTest(value=invalid):
                    result = self._write(root=root, report_path=report, result="BLOCKED",
                                         require_loop=True, awaiting_user=invalid)
                    self.assertEqual(result["code"], "command_refused")
                    self.assertIn("boolean", result["error"])
                    self.assertEqual(list(root.iterdir()), [report])
            result = self._write(root=root, report_path=report, result="APPROVED",
                                 require_loop=True, awaiting_user=True)
            self.assertEqual(result["code"], "command_refused")
            self.assertIn("BLOCKED", result["error"])
            self.assertEqual(list(root.iterdir()), [report])

    def test_awaiting_user_observation_preserves_both_recheck_scopes(self):
        from authority_ledger import LedgerWriter, obligation_key
        from loop_workflow import start

        gov = self.root / ".governance"
        start(self.root, unit_id="FIX-236", tier="inner", goal="Review the artifact",
              acceptance="Inspect the pinned revision")
        bound = self._write(result="NEEDS_CHANGE", unit_id="FIX-236", bind_files=["subject.txt"])
        unbound = self._write(result="NEEDS_CHANGE", reviewer="Observer", unit_id="FIX-236",
                              record_only=True)
        self.assertTrue(bound["wiring"]["wired"])
        self.assertFalse(unbound["wiring"]["wired"])
        task_key = unbound["obligations"][0]["id"]
        gate_key = bound["obligations"][0]["id"]
        runtime = gov / "flow-unit-runtime.json"
        journal = gov / "loop-event-log.jsonl"
        before = runtime.read_bytes(), journal.read_bytes()
        parked = self._write(result="BLOCKED", round_n=1, reviewer="Coordinator",
                             unit_id="FIX-236", record_only=True, awaiting_user=True)
        self.assertFalse(parked["artifacts"]["gate_applied"])
        self.assertIs(parked["awaiting_user"], True)
        self.assertEqual(parked["obligations"],
                         [{"id": task_key, "state": "kept_open", "by": parked["review_id"]}])
        self.assertEqual((runtime.read_bytes(), journal.read_bytes()), before)
        reread = LedgerWriter(gov)
        self.assertEqual({obligation_key(item) for item in reread.state["open_recheck_obligations"]},
                         {task_key, gate_key})
        txn = [event for event in reread.events if event["transaction_id"] == parked["ledger"]["transaction_id"]]
        self.assertEqual([event["kind"] for event in txn], ["review_recorded"])
        record = txn[0]["payload"]
        self.assertIs(record["awaiting_user"], True)
        self.assertNotIn("loop_binding", record)
        self.assertEqual(record["observed_loop"]["unit"], "FIX-236")
        self.assertNotIn("awaiting_user", (gov / "evidence-log.md").read_text(encoding="utf-8"))

    def test_approved_writes_file_and_evidence_row(self):
        summary = self._write()
        self.assertFalse(summary.get("error"))
        review_file = self.root / ".governance" / "review-FIX-236-R0.md"
        self.assertTrue(review_file.is_file())
        content = review_file.read_text(encoding="utf-8")
        self.assertIn("**审查结论**: **APPROVED**", content)
        ev = (self.root / ".governance" / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("REVIEW-FIX-236-R0", ev)
        self.assertIn("| FIX-236 |", ev)
        self.assertIn("APPROVED", ev)
        self.assertEqual(summary["trust"]["commit"], self.reviewed_commit)
        with mock.patch.object(review_record, "_git_output", wraps=review_record._git_output) as git:
            self.assertEqual(review_record.verify_review_trust(
                review_file, repo_root=self.root)["verdict"], "CLEAN")
        pinned = mock.call(self.root, "rev-parse", "--verify", "--quiet", self.reviewed_commit + "^{commit}")
        self.assertIn(pinned, git.call_args_list)
        self.assertNotIn(mock.call(self.root, "rev-parse", "--verify", "--quiet", "HEAD"), git.call_args_list)

    def test_approved_with_notes_writes_blocker_token(self):
        # AWN now requires one declared zero in the source report (FIX-559).
        (self.root / "report.md").write_text(
            "**APPROVED_WITH_NOTES**\n\nunresolved_blockers=0\n",
            encoding="utf-8")
        summary = self._write(result="APPROVED_WITH_NOTES")
        self.assertFalse(summary.get("error"))
        ev = (self.root / ".governance" / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("unresolved_blockers=0", ev)
        self.assertEqual(summary["review_id"], "REVIEW-FIX-236-R0")

    def test_blocker_registration_filters_bare_mentions_once(self):
        lines = ["__unresolved_blockers__", "`unresolved_blockers=0`"]
        with mock.patch.object(
                review_record, "_blocker_mention_only_line",
                wraps=review_record._blocker_mention_only_line) as is_mention:
            self.assertIsNone(review_record._registration_blocker_conflicts("\n".join(lines)))
        self.assertEqual(is_mention.call_args_list, [mock.call(line) for line in lines])

    def test_notes_accept_zero_and_ignore_markdown_examples(self):
        report = self.root / "report.md"
        report.write_text(
            "**APPROVED_WITH_NOTES**\n\nThe guide illustrates `unresolved_blockers` inline.\n"
            "> the previous round's counts are quoted without the key\n"
            "    an indented guide line without the key\n"
            "````markdown\n```\nunresolved_blockers=5\n```\n````\n"
            "- ~~~text\n  unresolved_blockers=4\n  ~~~\n"
            "1. ```yaml\n   unresolved_blockers=2\n   ```\n"
            "<!-- Previous round\nunresolved_blockers=3\n-->\n"
            "\n- **unresolved_blockers=0**\n1. unresolved_blocks=0\n"
            "- **unresolved_blockers**: 0\n- unresolved_blockers：0\n", encoding="utf-8")
        summary = self._write(result="APPROVED_WITH_NOTES")
        self.assertFalse(summary.get("error"), summary)

    def test_notes_refuse_invalid_declared_fields_before_any_record_is_written(self):
        report = self.root / "report.md"
        gov = self.root / ".governance"
        for field in ("unresolved_blockers=1", "- **unresolved_blockers = 12**",
                      "`unresolved_blockers=001`", "unresolved_blockers=0\nunresolved_blockers=2",
                      "unresolved_blockers=0\nunresolved_blockers=pending", "unresolved_blockers=-1",
                      "1. UNRESOLVED_BLOCKERS=2", "| unresolved_blockers=2 |", "unresolved_blockers=",
                      "- **unresolved_blockers**: 2", "unresolved_blockers：pending",
                      "unresolved_blockers=2 (pending sign-off)", "unresolved_blockers=not yet measured",
                      "12. ```yaml\n    unresolved_blockers=0\n    ```\n\nunresolved_blockers=2",
                      "The markup guide uses `<!--` for comments.\nunresolved_blockers=3",
                      "unresolved_blocks=2", "unresolved_blockers=" + "1" * 4500):
            with self.subTest(field=field):
                report.write_text("**APPROVED_WITH_NOTES**\n" + field + "\n", encoding="utf-8")
                summary = self._write(result="APPROVED_WITH_NOTES")
                self.assertEqual(summary["code"], "conflict_report_vs_record")
                self.assertTrue(summary["conflict"]["report_fields"])
                self.assertEqual(list(gov.iterdir()), [])

    def test_refused_notes_do_not_initialize_governance(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "report.md"
            report.write_text("unresolved_blockers=1\n", encoding="utf-8")
            result = self._write(result="APPROVED_WITH_NOTES", report_path=str(report), root=root)
            self.assertEqual(result["code"], "conflict_report_vs_record")
            self.assertEqual(list(root.iterdir()), [report])

    def test_needs_change_emits_revisit_required_fields(self):
        summary = self._write(result="NEEDS_CHANGE")
        self.assertTrue(summary["revisit_required"])
        self.assertEqual(summary["next_round"], "REVIEW-FIX-236-R1")
        self.assertEqual(summary["prev_report"], str(self.root / "report.md"))
        content = (self.root / ".governance" / "review-FIX-236-R0.md").read_text(
            encoding="utf-8")
        self.assertIn("复审必达", content)
        self.assertIn("next_round", content)

    def test_check30_live_scan_passes_on_machine_row(self):
        # FIX-690 K2: the fixture row is a legal single-round machine pass;
        # the retired escalation face emits nothing, so a clean machine row
        # still passes Check 30.  (The old FIX-657 effective-date pin is
        # gone with V3/V3E — DEC-592 item (1), P11.)
        self._write()
        gov = self.root / ".governance"
        with mock.patch.object(vw, "SAMPLE_PATH", gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", gov / "evidence-log.md"), \
             mock.patch.object(vw, "GOVERNANCE_DIR", gov):
            result = vw.check_review_closure()
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["violations"], [])

    def test_invalid_result_fails_closed(self):
        summary = self._write(result="MAYBE")
        self.assertIn("error", summary)
        self.assertFalse((self.root / ".governance" / "review-FIX-236-R0.md").exists())

    def test_round_continuity_r0_then_r1_passes_check30(self):
        # FIX-690 K2: see test_check30_live_scan_passes_on_machine_row — the
        # R0→R1 chain is a legal closure and the retired escalation face no
        # longer needs an effective-date pin.
        self._write(result="NEEDS_CHANGE")
        self._write(task_id="FIX-236", round_n=1, result="APPROVED")
        gov = self.root / ".governance"
        (gov / "plan-tracker.md").write_text(
            "# 项目配置\n\n### 优先级一览\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| P1 | FIX-236 | review-record fixture | — | 0.73.0 | ✅ 完成 |\n",
            encoding="utf-8",
        )
        with mock.patch.object(vw, "SAMPLE_PATH", gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", gov / "evidence-log.md"), \
             mock.patch.object(vw, "GOVERNANCE_DIR", gov):
            result = vw.check_review_closure()
        self.assertEqual(result["verdict"], "PASS", result["reason"])


class ReviewRecordScopeTests(unittest.TestCase):
    """FEAT-091: delta-revisit injection-scope recording.

    ``--scope full|delta`` (+ ``--delta-base`` anchor) records WHICH
    injection face the review ran against — the delta revisit contract
    (M7.4 T1 R2 注入面) made machine-persistable. Default ``full`` keeps
    every pre-FEAT-091 caller byte-compatible; illegal combos fail closed
    before anything is written.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="rrs_")
        self.root = Path(self.tmpdir)
        (self.root / ".governance").mkdir()
        _prepare_review_repository(self.root)

    def _write(self, **overrides):
        kwargs = {
            "task_id": "FIX-236",
            "round_n": 1,
            "result": "NEEDS_CHANGE",
            "report_path": str(self.root / "report-r1.md"),
            "reviewer": "Code Reviewer Noether",
            "root": self.root,
        }
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)

    def test_default_scope_is_full_and_carries_field_line(self):
        summary = self._write()
        self.assertFalse(summary.get("error"))
        self.assertEqual(summary["scope"], "full")
        content = (self.root / ".governance" / "review-FIX-236-R1.md"
                   ).read_text(encoding="utf-8")
        self.assertIn("- scope: full", content)
        self.assertNotIn("delta_base", content)

    def test_delta_scope_records_delta_base_field(self):
        prev = str(self.root / "review-FIX-236-R0.md")
        summary = self._write(scope="delta", delta_base=prev)
        self.assertFalse(summary.get("error"))
        self.assertEqual(summary["scope"], "delta")
        self.assertEqual(summary["delta_base"], prev)
        content = (self.root / ".governance" / "review-FIX-236-R1.md"
                   ).read_text(encoding="utf-8")
        self.assertIn("- scope: delta", content)
        self.assertIn("- delta_base: {0}".format(prev), content)
        # the revisit fields coexist with the scope face
        self.assertIn("next_round", content)

    def test_illegal_scope_fails_closed_without_write(self):
        summary = self._write(scope="partial")
        self.assertIn("error", summary)
        self.assertIn("scope", summary["error"])
        self.assertFalse(
            (self.root / ".governance" / "review-FIX-236-R1.md").exists())

    def test_delta_base_with_full_scope_fails_closed(self):
        summary = self._write(scope="full", delta_base="some-anchor")
        self.assertIn("error", summary)
        self.assertIn("delta", summary["error"])
        self.assertFalse(
            (self.root / ".governance" / "review-FIX-236-R1.md").exists())

    def test_cli_wires_scope_and_delta_base_into_writer(self):
        """The verify_workflow thin entry forwards the new flags (FEAT-091);
        --scope choices are argparse-enforced (exit 2 on illegal value)."""
        buf = io.StringIO()
        args = SimpleNamespace(
            task="FIX-236", round=1, result="APPROVED",
            report=str(self.root / "report.md"), reviewer="CLI Reviewer",
            unit=None, gate=None, scope="delta",
            delta_base=str(self.root / "prev.md"))
        with mock.patch("review_record.write_review_record",
                        return_value={"ok": True}) as writer, \
             redirect_stdout(buf):
            vw.cmd_review_record(args)
        writer.assert_called_once()
        _, call_kwargs = writer.call_args
        self.assertEqual(call_kwargs["scope"], "delta")
        self.assertEqual(call_kwargs["delta_base"], str(self.root / "prev.md"))

    def test_round_two_defaults_delta_when_scope_is_omitted(self):
        """FEAT-153 / D7: R2+ re-reviews default to delta; round 1 stays full."""
        prev = str(self.root / "review-FIX-236-R1.md")
        report = self.root / "report-r2.md"
        report.write_text("R2 review report" + chr(10), encoding="utf-8")
        summary = self._write(round_n=2, result="APPROVED",
                              report_path=str(report),
                              delta_base=prev)
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["scope"], "delta")
        self.assertEqual(summary["scope_defaulted"], "delta")
        content = (self.root / ".governance" / "review-FIX-236-R2.md"
                   ).read_text(encoding="utf-8")
        self.assertIn("- scope: delta", content)
        self.assertIn("- delta_base: {0}".format(prev), content)

    def test_explicit_full_at_round_two_overrides_the_delta_default(self):
        report = self.root / "report-r2-full.md"
        report.write_text("R2 full review report" + chr(10), encoding="utf-8")
        summary = self._write(round_n=2, result="APPROVED",
                              report_path=str(report),
                              scope="full")
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["scope"], "full")
        self.assertNotIn("scope_defaulted", summary)


class ReviewRecordWiringTests(unittest.TestCase):
    """Wiring A: mapping resolution, explicit unit/gate wiring, best-effort degrade."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="rrw_")
        self.root = Path(self.tmpdir)
        (self.root / ".governance").mkdir()
        _prepare_review_repository(self.root)

    def test_independent_observations_never_derive_a_gate_from_report_names(self):
        for rnd, name in enumerate(("report.md", "review-FIX-236-CODE-R0.md")):
            summary = review_record.write_review_record(
                task_id="FIX-236", round_n=rnd, result="APPROVED", report_path=self.root / name, root=self.root)
            self.assertFalse(summary["wiring"]["wired"])
            self.assertEqual(summary["wiring"]["decision"], "recorded")
            self.assertTrue((self.root / ".governance" / f"review-FIX-236-R{rnd}.md").is_file())
        self.assertFalse((self.root / ".governance" / "flow-unit-runtime.json").exists())

    def test_explicit_unit_gate_wires_approved_to_exit(self):
        unit_id = "shitu.story.Skeleton"
        from loop_workflow import start, runtime_path as state_file
        start(self.root, unit_id=unit_id, task="FIX-236", goal="Deliver repair", tier="inner",
              acceptance="The observed behavior satisfies the acceptance test")
        runtime_path = state_file(self.root)
        (self.root / "report.md").write_text("**审查结论**: **APPROVED**", encoding="utf-8")
        summary = review_record.write_review_record(
            task_id="FIX-236", round_n=0, result="APPROVED",
            report_path=str(self.root / "report.md"), root=self.root,
            unit_id=unit_id, gate_id="G6", reviewer="Code Reviewer", require_loop=True,
        )
        wiring = summary["wiring"]
        self.assertTrue(wiring["wired"])
        self.assertEqual(wiring["decision"], "exit")
        self.assertEqual(wiring["status"], "success")
        self.assertTrue(summary["artifacts"]["gate_applied"])
        self.assertTrue(any("loop status --unit " + unit_id in note for note in summary["notes"]))
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        unit = [u for u in payload["flow_units"] if u["flow_unit_id"] == unit_id][0]
        self.assertEqual(unit["gate_state"]["status"], "passed")

    def test_explicit_unit_gate_needs_change_drives_iterate(self):
        unit_id = "shitu.story.Skeleton"
        from loop_workflow import start, runtime_path as state_file
        start(self.root, unit_id=unit_id, task="FIX-236", goal="Deliver repair", tier="inner",
              acceptance="The observed behavior satisfies the acceptance test")
        runtime_path = state_file(self.root)
        (self.root / "report.md").write_text("**审查结论**: **NEEDS_CHANGE**", encoding="utf-8")
        summary = review_record.write_review_record(
            task_id="FIX-236", round_n=0, result="NEEDS_CHANGE",
            report_path=str(self.root / "report.md"), root=self.root,
            unit_id=unit_id, gate_id="G6", reviewer="Code Reviewer", require_loop=True,
        )
        wiring = summary["wiring"]
        self.assertTrue(wiring["wired"])
        self.assertEqual(wiring["decision"], "iterate")
        self.assertEqual(wiring["status"], "success")

    def test_missing_foreign_and_misdirected_scopes_cannot_record_a_verdict(self):
        runtime = self.root / ".governance" / "flow-unit-runtime.json"
        for label in ("missing", "historical", "elsewhere"):
            with self.subTest(label=label):
                if label == "historical":
                    runtime.write_bytes(b'{"schema_version":"1.0"}')
                summary = review_record.write_review_record(
                    task_id="FIX-236", round_n=0, result="APPROVED", reviewer="Code Reviewer",
                    report_path=self.root / "report.md", root=self.root,
                    unit_id="missing", gate_id="G6",
                    runtime_file=self.root / "other.json" if label == "elsewhere" else runtime)
                self.assertEqual(summary["code"], "loop_binding", summary)
                self.assertFalse((self.root / ".governance" / "review-FIX-236-R0.md").exists())
                if label != "missing":
                    self.assertEqual(runtime.read_bytes(), b'{"schema_version":"1.0"}')


class ReviewLineGovernanceTests(unittest.TestCase):
    """FIX-664 — write-side review-line identity, C5 isolation and guidance.

    The line identity is ``(task, gate)``; the unit only binds the receipt.
    Every test drives the public writer against a real runtime + ledger, so a
    refusal is proven to leave no review file and no ledger event behind.
    """

    TASK = "FIX-664"
    DAY = "2026-12-12"

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="rr664_")
        self.root = Path(self.tmpdir)
        (self.root / ".governance").mkdir()
        _prepare_review_repository(self.root)
        from loop_workflow import start
        start(self.root, unit_id=self.TASK, tier="inner",
              goal="Govern the review line", acceptance="The line is governed")

    # ── fixture faces ──────────────────────────────────────────────────────
    def _report(self, result, round_n):
        path = self.root / ".governance" / f"observation-{round_n}.md"
        text = "Reviewed the candidate against its acceptance criteria.\n"
        if result == "APPROVED_WITH_NOTES":
            text += "\nunresolved_blockers=0\n"
        text += f"\n**{result}**\n"
        path.write_text(text, encoding="utf-8")
        return path.relative_to(self.root).as_posix()

    def _register(self, result, *, round_n, **overrides):
        kwargs = dict(
            root=self.root, task_id=self.TASK, round_n=round_n, result=result,
            report_path=self._report(result, round_n),
            reviewer="Code Reviewer", record_only=True,
            unit_id=self.TASK, require_loop=True, bind_files=["subject.txt"])
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)

    # FIX-690 K2 / K-07: the F-02 pending-question fixture helpers
    # (``_write_questions`` and ``_write_decisions``) are DELETED with the
    # accepted-degraded chain they fed.  This file no longer constructs an
    # F-02 sheet; F-02 is being retired by K4 (no new registration/ask).

    def _append_gate_event(self, round_n, verdict="APPROVED", gate="G6", *,
                           task_id=None, unit=None):
        """One prior machine gate receipt (the write-side line source)."""
        from authority_ledger import LedgerWriter
        task_id = task_id or self.TASK
        unit = unit or task_id
        writer = LedgerWriter(self.root / ".governance", actor="review_record")
        writer.transact([("review_recorded", {
            "review_id": f"REVIEW-{task_id}-R{round_n}",
            "task_id": task_id,
            "round": round_n,
            "verdict": verdict,
            "reviewer": "Code Reviewer",
            "report_path": "prior-report.md",
            "report_sha256": "0" * 64,
            "commit": "git:unavailable",
            "worktree": "clean",
            "bindings": [],
            "scope": "full",
            "loop_binding": {
                "unit": unit, "gate": gate,
                "iteration": 0, "attempt": round_n},
        })])

    def _review_events(self):
        from authority_ledger import LedgerWriter
        return [event for event in LedgerWriter(self.root / ".governance").events
                if event.get("kind") == "review_recorded"]

    # ── rule 1: C5 accepted-degraded line isolation — DELETED (FIX-690 K2) ──
    # Six cases removed with the accepted-degraded chain: the C5 closure, the
    # reopen decision, the cross-unit closure and the unreadable-originals
    # fail-closed arms all tested behavior that no longer exists
    # (DEC-592 item (1)「不问了，自动换做法并告诉我」, DEC-638, DEC-640, P11;
    # design redo-k2.r5 §4「降级接受链」).  A further round on a line is now
    # judged by the path window / Check 30 V7, not by a reopen decision.
    # The deleted case names are listed in the K2 implementation receipt.

    # ── rule 2: segment boundary guidance ──────────────────────────────────
    def test_boundary_r3_without_earlier_rework_has_no_guidance(self):
        for round_n in range(3):
            self._append_gate_event(round_n)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            summary = self._register("NEEDS_CHANGE", round_n=3)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["next_round"], "REVIEW-FIX-664-R4")
        self.assertNotIn("next_round_guidance", summary)
        self.assertNotIn("FUSE GUIDANCE", stderr.getvalue())
        review_text = (self.root / ".governance/review-FIX-664-R3.md").read_text(
            encoding="utf-8")
        self.assertIn("- next_round: REVIEW-FIX-664-R4", review_text)
        self.assertNotIn("next_round_guidance", review_text)

    def test_boundary_r5_fourth_rework_reports_the_path_limit_reached(self):
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            summary = self._register("NEEDS_CHANGE", round_n=5)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["next_round"], "REVIEW-FIX-664-R6")
        # FIX-690 K1 (design 1.2 step 3 / 2.2, DEC-592 (1)): the fourth
        # NEEDS_CHANGE no longer asks for an F-02 escalation — it registers
        # a path-switch; no goal artifact here, so the bridge discloses
        # ``no_goal`` (the task-level evidence line is out of scope for K1).
        self.assertIn("path-switch", summary["next_round_guidance"])
        self.assertIn("review-record: FUSE GUIDANCE:", stderr.getvalue())
        self.assertEqual("no_goal", summary["bridge_trigger"]["result"])

    def test_boundary_r6_third_rework_is_the_last_permitted_round(self):
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "ABORTED",
                 "UNKNOWN", "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        with redirect_stderr(io.StringIO()):
            summary = self._register("NEEDS_CHANGE", round_n=6)
        self.assertNotIn("error", summary, summary)
        self.assertEqual(summary["next_round"], "REVIEW-FIX-664-R7")
        self.assertIn("last permitted rework round",
                      summary["next_round_guidance"])

    def test_limit_guidance_carries_the_full_line_key_and_command(self):
        """FIX-690 MK6R N1 (DEC-592 (1), DEC-638, P11).

        The receipt guidance is the FINAL output (``next_round_guidance`` and
        stderr), not a source string: the line key is the full
        ``<task>:<gate>`` and the command carries every goal-bridge
        parameter. It is then substituted and run through the REAL bridge —
        the limit round's own receipt fills the trigger fields.
        """
        import shlex
        self._write_goal_artifact()
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            summary = self._register("NEEDS_CHANGE", round_n=5)
        self.assertNotIn("error", summary, summary)
        guidance = summary["next_round_guidance"]
        for fragment in ("--goal bridge-goal", "--line-key FIX-664:G6",
                         "--path-id", "--switch-type", "--idea",
                         "--unresolved-findings", "--stagnation-evidence",
                         "trigger_review=REVIEW-FIX-664-R5"):
            self.assertIn(fragment, guidance)
        self.assertIn(guidance, stderr.getvalue())
        self.assertIn("goal-bridge --action path-switch", stderr.getvalue())

        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        marker = artifact["path_state"]["line_pending"]["FIX-664:G6"]
        self.assertEqual("REVIEW-FIX-664-R5", marker["trigger_review"])
        start = guidance.index("goal-bridge --action path-switch")
        end = guidance.index("; do not stop", start)
        substitutions = {
            "<path-id>": "limit-path-1",
            "<menu-id>": "narrow-step",
            "<idea>": "Narrow the failing step",
            "<unresolved finding>": "The reviewed step is still failing",
            "<trigger-id>": marker["trigger_id"],
        }
        argv = []
        for token in shlex.split(guidance[start:end]):
            for key, value in substitutions.items():
                token = token.replace(key, value)
            argv.append(token)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.root), *argv],
            cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        registered = json.loads(proc.stdout)
        self.assertFalse(registered.get("error"), registered)
        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        self.assertTrue(artifact["path_state"]["line_paths"]["FIX-664:G6"])

    def test_limit_guidance_points_to_the_task_line_without_a_goal(self):
        """FIX-690 MK6R N1: no goal artifact means no goal line — the
        guidance names the task-level exit (M1's canonical command) instead
        of a command the bridge would refuse."""
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        with redirect_stderr(io.StringIO()):
            summary = self._register("NEEDS_CHANGE", round_n=5)
        self.assertNotIn("error", summary, summary)
        guidance = summary["next_round_guidance"]
        self.assertIn("evidence-append --type 换路径 --task FIX-664", guidance)
        for fragment in ('--description "<change note; 目标对齐：',
                         '--basis "<fact basis>"', "--artifacts <artifacts>",
                         "--path-trigger-id <trigger-id>",
                         "--path-switch-type <menu-id>",
                         "--path-unresolved-findings",
                         "--path-line record_only",
                         "--path-trigger-review REVIEW-FIX-664-R5"):
            self.assertIn(fragment, guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)

    def _run_goal_command(self, guidance):
        """Run the printed goal-line command through the REAL bridge."""
        import shlex
        start = guidance.index("goal-bridge --action path-switch")
        end = guidance.index("; do not stop", start)
        substitutions = {
            "<path-id>": "limit-path-1",
            "<menu-id>": "narrow-step",
            "<idea>": "Narrow the failing step",
            "<unresolved finding>": "The reviewed step is still failing",
        }
        argv = []
        for token in shlex.split(guidance[start:end]):
            for key, value in substitutions.items():
                token = token.replace(key, value)
            argv.append(token)
        return subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.root), *argv],
            cwd=self.root, capture_output=True, encoding="utf-8")

    def _marker(self):
        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        return artifact["path_state"]["line_pending"]["FIX-664:G6"]

    def test_pre_limit_warning_does_not_bind_this_rounds_receipt(self):
        """MK6R-M1: the warning branch (one more NEEDS_CHANGE reaches the
        limit) must not print a command bound to THIS round's receipt; the
        next, actual limit round prints its own command and it works."""
        self._write_goal_artifact()
        for round_n in (0, 1):
            self._append_gate_event(round_n, verdict="NEEDS_CHANGE")
        with redirect_stderr(io.StringIO()):
            warning = self._register("NEEDS_CHANGE", round_n=2)
        guidance = warning["next_round_guidance"]
        self.assertIn("last permitted rework round", guidance)
        self.assertNotIn("the limit is reached", guidance)
        self.assertNotIn("trigger_review=REVIEW-FIX-664-R2", guidance)
        self.assertNotIn("--stagnation-evidence", guidance)
        with redirect_stderr(io.StringIO()):
            limit = self._register("NEEDS_CHANGE", round_n=3)
        guidance = limit["next_round_guidance"]
        self.assertIn("the limit is reached", guidance)
        self.assertIn("trigger_review=REVIEW-FIX-664-R3", guidance)
        marker = self._marker()
        self.assertIn("trigger_id=" + marker["trigger_id"], guidance)
        proc = self._run_goal_command(guidance)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_blocked_guidance_uses_the_real_bridge_marker(self):
        """MK6R-M2: a BLOCKED round without --awaiting-user triggers the
        bridge hook, which establishes a managed marker; the guidance must
        carry its real trigger id (an invented shape-valid id is refused)."""
        self._write_goal_artifact()
        with redirect_stderr(io.StringIO()):
            summary = self._register("BLOCKED", round_n=0)
        guidance = summary["next_round_guidance"]
        marker = self._marker()
        self.assertIn("trigger_id=" + marker["trigger_id"], guidance)
        self.assertIn("trigger_review=REVIEW-FIX-664-R0", guidance)
        self.assertNotIn("no managed marker", guidance)
        wrong = guidance.replace("trigger_id=" + marker["trigger_id"],
                                 "trigger_id=deadbeef0000")
        refused = self._run_goal_command(wrong)
        self.assertEqual(2, refused.returncode)
        self.assertIn("must contain trigger_id=" + marker["trigger_id"],
                      refused.stdout + refused.stderr)
        proc = self._run_goal_command(guidance)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_blocked_without_a_marker_uses_the_no_marker_path(self):
        """MK6R-M2/M3: when the hook establishes no marker but a goal line is
        usable, the guidance keeps the goal line and drops trigger_id; the
        bridge verifies the limit round from the ledger instead."""
        self._write_goal_artifact()
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={"result": "disclosed",
                                      "error": "fixture hook failure"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=0)
        guidance = summary["next_round_guidance"]
        self.assertIn("no managed marker", guidance)
        self.assertIn("trigger_review=REVIEW-FIX-664-R0", guidance)
        evidence = guidance.split("--stagnation-evidence")[1].split(
            "; do not stop")[0]
        self.assertNotIn("trigger_id=", evidence)
        proc = self._run_goal_command(guidance)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_hook_failure_with_an_existing_marker_does_not_claim_none(self):
        """FIX-690 MK6R5 (DEC-651, addendum-2 §4, KI3): a disclosed hook is
        not proof that the line has no marker — but a persisted marker that
        still points to an OLDER round is no longer a dead end. The guidance
        prints THIS limit round's receipt without a trigger id; the
        path-switch entry recomputes the marker from the ledger, refreshes
        it and writes the trigger id itself, so the first registration
        succeeds (no status query first, no pre-known id).

        P11 basis: this test used to pin "re-read/sync instead of printing a
        trigger-less command" — that encoded the pre-DEC-651 rule (a marker
        refreshed by the entry required the caller's post-recompute id).
        DEC-651 / addendum-2 §3.1 replaced that rule and KI3 implemented it
        in the bridge entry; the assertion is rewritten to the new chain
        instead of preserving an expectation the design no longer holds.
        """
        self._write_goal_artifact()
        with redirect_stderr(io.StringIO()):
            first = self._register("BLOCKED", round_n=0)
        marker = self._marker()
        self.assertIn(marker["trigger_id"], first["next_round_guidance"])
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={"result": "disclosed",
                                      "error": "fixture lock busy"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=1)
        self.assertNotIn("error", summary, summary)
        # A hook failure is a disclosure, not a rollback: the ledger event
        # and the review file of this round are committed.
        self.assertIn("REVIEW-FIX-664-R1", [
            (event.get("payload") or {}).get("review_id")
            for event in self._review_events()])
        self.assertTrue((self.root / ".governance" /
                         "review-FIX-664-R1.md").is_file())
        guidance = summary["next_round_guidance"]
        self.assertNotIn("no managed marker", guidance)
        # DEC-651: no read-only status query first, never the stale id, and
        # an executable command bound to THIS limit round's receipt only.
        self.assertNotIn("goal-bridge --action status", guidance)
        self.assertNotIn(marker["trigger_id"], guidance)
        self.assertIn("goal-bridge --action path-switch", guidance)
        self.assertIn("--line-key FIX-664:G6", guidance)
        evidence = guidance.split("--stagnation-evidence")[1].split(
            "; do not stop")[0]
        self.assertIn("trigger_review=REVIEW-FIX-664-R1", evidence)
        self.assertNotIn("trigger_id=", evidence)
        self.assertIn("recomputes", guidance)
        self.assertIn("refresh", guidance)
        # The printed command must work on the FIRST run: the entry itself
        # refreshes the stale marker and writes the trigger id.
        proc = self._run_goal_command(guidance)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        records = artifact["path_state"]["line_paths"]["FIX-664:G6"]
        self.assertEqual(1, len(records))
        self.assertEqual("REVIEW-FIX-664-R1", records[0]["trigger_review"])
        self.assertTrue(records[0]["trigger_id"])
        self.assertNotIn("FIX-664:G6", artifact["path_state"]["line_pending"])

    def test_hook_reconcile_no_conclusion_discloses_instead_of_registering(self):
        """MK6-M1 (R42): the real hook returns its old pending marker when
        its ledger recompute has NO CONCLUSION — the returned marker is not
        verified as the current limit round. The ledger event and review
        file still complete; the guidance discloses the failure and the
        read-only status query, prints no immediate registration command and
        does not route to the task-level line. Once the read is restored,
        R1 registers through the existing path-switch entry.

        Only the read the recompute depends on is replaced; the real
        ``note_review_segment_limit`` / ``_review_limit_trigger`` runs."""
        self._write_goal_artifact()
        with redirect_stderr(io.StringIO()):
            self._register("BLOCKED", round_n=0)
        marker = self._marker()
        self.assertEqual("REVIEW-FIX-664-R0", marker["trigger_review"])
        with mock.patch("goal_bridge._review_line_events",
                        side_effect=ValueError(
                            "review ledger unreadable: fixture")):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=1)
        self.assertNotIn("error", summary, summary)
        self.assertIn("REVIEW-FIX-664-R1", [
            (event.get("payload") or {}).get("review_id")
            for event in self._review_events()])
        self.assertTrue((self.root / ".governance" /
                         "review-FIX-664-R1.md").is_file())
        # The hook really returned already_pending with the old R0 marker
        # and reconcile.result == no_conclusion (MK6R6-N1: pin the returned
        # round and id to the marker read after round 0, so this case cannot
        # pass by a hook face that returned no fields at all).
        self.assertEqual("already_pending", summary["bridge_trigger"]["result"])
        self.assertEqual("no_conclusion",
                         summary["bridge_trigger"]["reconcile"]["result"])
        self.assertEqual(marker["trigger_review"],
                         summary["bridge_trigger"]["trigger_review"])
        self.assertEqual(marker["trigger_id"],
                         summary["bridge_trigger"]["trigger_id"])
        guidance = summary["next_round_guidance"]
        self.assertIn("NO CONCLUSION", guidance)
        self.assertIn("review ledger unreadable: fixture", guidance)
        self.assertIn("goal-bridge --action status --goal bridge-goal",
                      guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("register the path switch now", guidance.lower())
        self.assertNotIn("REVIEW-FIX-664-R0", guidance)
        self.assertNotIn(marker["trigger_id"], guidance)
        # Read restored: R1 registers on the first try through the existing
        # entry (the entry recomputes and refreshes the stale marker).
        proc = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.root),
             "goal-bridge", "--action", "path-switch",
             "--goal", "bridge-goal", "--line-key", "FIX-664:G6",
             "--path-id", "recovered-path", "--switch-type", "narrow-step",
             "--idea", "Recover after the ledger read is restored",
             "--unresolved-findings",
             "The reviewed step is still failing",
             "--stagnation-evidence", "trigger_review=REVIEW-FIX-664-R1"],
            cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        records = artifact["path_state"]["line_paths"]["FIX-664:G6"]
        self.assertEqual(1, len(records))
        self.assertEqual("REVIEW-FIX-664-R1", records[0]["trigger_review"])
        self.assertNotIn("FIX-664:G6", artifact["path_state"]["line_pending"])

    def _write_goal_artifact_with_pending(self, pending):
        """The base artifact plus a raw ``line_pending`` value (MK6R3-M2)."""
        path = self._write_goal_artifact()
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["path_state"]["line_pending"] = pending
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return path

    def _assert_malformed_marker_disclosure(self, pending):
        self._write_goal_artifact_with_pending(pending)
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={"result": "disclosed",
                                      "error": "fixture lock busy"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=0)
        # No uncaught exception: the registration completes and every file
        # face after the ledger commit is consistent with it.
        self.assertNotIn("error", summary, summary)
        self.assertIn("REVIEW-FIX-664-R0", [
            (event.get("payload") or {}).get("review_id")
            for event in self._review_events()])
        self.assertTrue((self.root / ".governance" /
                         "review-FIX-664-R0.md").is_file())
        log = (self.root / ".governance" / "evidence-log.md").read_text(
            encoding="utf-8")
        self.assertIn("REVIEW-FIX-664-R0", log)
        guidance = summary["next_round_guidance"]
        self.assertIn("cannot be verified", guidance)
        # No direct registration command it cannot verify (MK6R3-M2).
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("register the path switch now", guidance.lower())

    def test_hook_failure_with_a_non_dict_pending_collection_discloses(self):
        """MK6R3-M2 (FIX-690 MK6R5 item 3): the post-commit marker read must
        not raise when ``line_pending`` itself is not a dict (e.g. a nonempty
        int). The marker is unverifiable: disclose, never print a direct
        command, and keep the ledger/file faces of this round intact."""
        self._assert_malformed_marker_disclosure(7)

    def test_hook_failure_with_a_non_dict_pending_entry_discloses(self):
        """MK6R3-M2 (FIX-690 MK6R5 item 3): a ``line_pending`` entry that is
        not a dict (e.g. a string) is the same unverifiable-marker case."""
        self._assert_malformed_marker_disclosure({"FIX-664:G6": "stale-token"})

    def test_pending_trigger_id_array_is_disclosed_not_used(self):
        """MK6-M2 (R42): a non-string trigger id must not be stringified
        into a machine marker — the marker is unverifiable and no direct
        registration command is printed."""
        self._assert_malformed_marker_disclosure({
            "FIX-664:G6": {"trigger_id": ["invalid"],
                           "trigger_review": "REVIEW-FIX-664-R0"}})

    def test_pending_trigger_review_object_is_disclosed_not_used(self):
        """MK6-M2 (R42): a non-string trigger round must not be read as an
        older round (which would print a trigger-less instant command)."""
        self._assert_malformed_marker_disclosure({
            "FIX-664:G6": {"trigger_id": "abc123",
                           "trigger_review": {"round": 0}}})

    def test_pending_trigger_id_leading_whitespace_is_disclosed(self):
        """MK6R6-M1 (R43): the machine trigger id is validated on the RAW
        string — a leading space is not trimmed into a usable identity."""
        self._assert_malformed_marker_disclosure({
            "FIX-664:G6": {"trigger_id": " abc123",
                           "trigger_review": "REVIEW-FIX-664-R0"}})

    def test_pending_trigger_review_trailing_whitespace_is_disclosed(self):
        """MK6R6-M1 (R43): a trailing space in the trigger round is rejected
        on the raw string, not trimmed into a fresh marker round."""
        self._assert_malformed_marker_disclosure({
            "FIX-664:G6": {"trigger_id": "abc123",
                           "trigger_review": "REVIEW-FIX-664-R0 "}})

    def test_hook_pending_with_leading_whitespace_trigger_id_is_disclosed(self):
        """MK6R6-M1 (R43): the hook-returned pending path runs the same raw
        field validation — a leading-whitespace trigger id from the hook is
        disclosed, never trimmed into an executable command."""
        self._write_goal_artifact()
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={
                            "result": "pending",
                            "trigger_id": " abc123",
                            "trigger_review": "REVIEW-FIX-664-R0",
                            "reconcile": {"result": "pending"}}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=0)
        self.assertNotIn("error", summary, summary)
        self.assertEqual("pending", summary["bridge_trigger"]["result"])
        guidance = summary["next_round_guidance"]
        self.assertIn("cannot be verified", guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("trigger_id=abc123", guidance)

    def test_multiple_goals_without_a_selection_does_not_route_to_the_task_line(self):
        """MK6R2-M2: several usable goals + a failed selection is an UNKNOWN,
        not "no goal line"; it must not demand an immediate task-level row."""
        self._write_goal_artifact()
        base = self.root / ".governance" / "goal-bridge"
        (base / "bridge-goal-2.json").write_text(json.dumps({
            "schema_version": 1, "goal_id": "bridge-goal-2",
            "task_ref": self.TASK, "state": "RUNNING", "revision": 9,
            "path_state": {"line_parked": {}, "line_paths": {},
                           "line_pending": {}}}), encoding="utf-8")
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={"result": "disclosed",
                                      "error": "fixture lock busy"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("NEEDS_CHANGE", round_n=5)
        guidance = summary["next_round_guidance"]
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("register the path switch now", guidance.lower())
        self.assertIn("multiple RUNNING goal", guidance)
        self.assertIn("bridge-goal-2", guidance)
        self.assertIn("line_review.reconcile.multiple_goals.hook_goal_id",
                      guidance)
        queried = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"), "--project-root",
             str(self.root), "goal-bridge", "--action", "status",
             "--goal", "bridge-goal-2"],
            cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(0, queried.returncode, queried.stdout + queried.stderr)
        # MK6-N2 (R42): query a NON-selected candidate and parse the status
        # response — the selection field must still name the higher-revision
        # goal (revision 9), not the queried one (revision 1).
        non_selected = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"), "--project-root",
             str(self.root), "goal-bridge", "--action", "status",
             "--goal", "bridge-goal"],
            cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(0, non_selected.returncode,
                         non_selected.stdout + non_selected.stderr)
        status = json.loads(non_selected.stdout)
        multiple = status["line_review"]["reconcile"]["multiple_goals"]
        self.assertEqual("bridge-goal-2", multiple["hook_goal_id"])

    def test_multiple_goals_use_the_bridge_selection(self):
        """MK6R2-M2 contrast: a successful selection registers on the goal
        line the bridge picked, never on the task-level evidence line."""
        self._write_goal_artifact()
        base = self.root / ".governance" / "goal-bridge"
        (base / "bridge-goal-2.json").write_text(json.dumps({
            "schema_version": 1, "goal_id": "bridge-goal-2",
            "task_ref": self.TASK, "state": "RUNNING", "revision": 9,
            "path_state": {"line_parked": {}, "line_paths": {},
                           "line_pending": {}}}), encoding="utf-8")
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        with redirect_stderr(io.StringIO()):
            summary = self._register("NEEDS_CHANGE", round_n=5)
        guidance = summary["next_round_guidance"]
        self.assertIn("--goal bridge-goal-2", guidance)
        self.assertIn("--line-key FIX-664:G6", guidance)
        proc = self._run_goal_command(guidance)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        artifact = json.loads((base / "bridge-goal-2.json").read_text(
            encoding="utf-8"))
        self.assertTrue(artifact["path_state"]["line_paths"]["FIX-664:G6"])
        log = (self.root / ".governance" / "evidence-log.md").read_text(
            encoding="utf-8")
        self.assertNotIn("| FIX-664 | 换路径 |", log)

    def test_parked_handoff_guidance_uses_the_current_handoff(self):
        """MK6R3-N2: a parked line re-enters on the CURRENT handoff marker
        plus new information — never on the pre-park pending marker."""
        self._write_goal_artifact()
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={
                            "result": "parked", "trigger_id": "park-token",
                            "handoff": {"trigger_review": "REVIEW-FIX-664-R0"}}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=0)
        guidance = summary["next_round_guidance"]
        self.assertIn("PRE-PARK", guidance)
        self.assertIn("handoff round: REVIEW-FIX-664-R0", guidance)
        self.assertIn("DEC-<n>", guidance)
        self.assertIn("goal-bridge --action status --goal bridge-goal", guidance)
        self.assertNotIn("register the path switch now", guidance.lower())

    def test_already_parked_without_a_handoff_round_says_so(self):
        self._write_goal_artifact()
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={"result": "already_parked",
                                      "trigger_id": "park-token"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("BLOCKED", round_n=0)
        guidance = summary["next_round_guidance"]
        self.assertIn("no handoff round was returned", guidance)
        self.assertIn("PRE-PARK", guidance)
        self.assertNotIn("register the path switch now", guidance.lower())

    def test_limit_guidance_uses_the_task_line_when_the_bridge_is_disabled(self):
        """MK6R-M3: bridge disabled + an existing goal artifact is still the
        task-level exit (record_path_switch refuses a disabled bridge)."""
        self._write_goal_artifact()
        for round_n, verdict in enumerate(
                ("NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
                 "ABORTED", "UNKNOWN")):
            self._append_gate_event(round_n, verdict=verdict)
        with mock.patch.dict(os.environ, {"GOVERNANCE_GOAL_BRIDGE": "off"}):
            with redirect_stderr(io.StringIO()):
                summary = self._register("NEEDS_CHANGE", round_n=5)
        guidance = summary["next_round_guidance"]
        self.assertIn("evidence-append --type 换路径 --task FIX-664", guidance)
        self.assertIn("goal bridge disabled", guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)

    # ── FIX-690 K1: bridge line hooks + parked-line guard ───────────────
    def _write_goal_artifact(self, *, line_parked=None, line_paths=None,
                             task_ref=None, raw=None):
        state_dir = self.root / ".governance" / "goal-bridge"
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / "bridge-goal.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
            return path
        path.write_text(json.dumps({
            "schema_version": 1, "goal_id": "bridge-goal",
            "task_ref": task_ref or self.TASK, "state": "RUNNING",
            "revision": 1,
            "path_state": {"line_parked": line_parked or {},
                           "line_paths": line_paths or {}},
        }), encoding="utf-8")
        return path

    def test_review_limit_hook_writes_the_line_pending_for_the_task_goal(self):
        self._write_goal_artifact()
        for round_n in range(3):
            self._append_gate_event(round_n, verdict="NEEDS_CHANGE")
        with redirect_stderr(io.StringIO()):
            summary = self._register("NEEDS_CHANGE", round_n=3)
        self.assertNotIn("error", summary, summary)
        self.assertEqual("pending", summary["bridge_trigger"]["result"],
                         summary["bridge_trigger"])
        artifact = json.loads((self.root / ".governance" / "goal-bridge" /
                               "bridge-goal.json").read_text(encoding="utf-8"))
        pending = artifact["path_state"]["line_pending"]["FIX-664:G6"]
        self.assertEqual("REVIEW-FIX-664-R3", pending["trigger_review"])
        self.assertEqual("review_segment_limit", pending["trigger_source"])
        self.assertFalse(artifact["path_state"].get("switch_pending", False))
        self.assertFalse(artifact["path_state"].get("parked", False))

    def test_approved_with_notes_hook_calls_the_line_reconciler(self):
        for round_n in range(3):
            self._append_gate_event(round_n, verdict="NEEDS_CHANGE")
        with mock.patch("goal_bridge.note_review_accepted",
                        return_value={"result": "accepted"}) as accepted:
            summary = self._register("APPROVED_WITH_NOTES", round_n=3)
        self.assertNotIn("error", summary, summary)
        self.assertEqual({"result": "accepted"}, summary["bridge_trigger"])
        accepted.assert_called_once()
        self.assertEqual("FIX-664", accepted.call_args.args[0])
        self.assertEqual("G6", accepted.call_args.kwargs["gate"])

    def test_bridge_hook_failure_still_registers_and_discloses(self):
        """K1R 必改 2(b) / design 5.3 item 13 (DEC-592 (1), DEC-638).

        The hook's goal_bridge import fails AFTER the ledger commit and
        BEFORE the file faces.  The registration must still succeed and
        disclose; nothing may escape the post-commit window.
        """
        import types
        import goal_bridge as real_bridge
        self._write_goal_artifact()
        for round_n in range(3):
            self._append_gate_event(round_n, verdict="NEEDS_CHANGE")
        fake = types.SimpleNamespace(
            line_path_records=real_bridge.line_path_records,
            review_path_window=real_bridge.review_path_window,
            # Deliberately no note_review_* attributes: the hook's import
            # raises ImportError inside the post-commit window.
        )
        with mock.patch.dict(sys.modules, {"goal_bridge": fake}):
            summary = self._register("NEEDS_CHANGE", round_n=3)
        self.assertNotIn("error", summary, summary)
        self.assertTrue(summary.get("bridge_trigger_disclosed"), summary)
        self.assertEqual("disclosed", summary["bridge_trigger"]["result"])
        self.assertIn("bridge_trigger", summary)
        self.assertTrue((self.root / ".governance/review-FIX-664-R3.md")
                        .is_file())
        ids = [event["payload"]["review_id"] for event in self._review_events()]
        self.assertIn("REVIEW-FIX-664-R3", ids)
        self.assertEqual(4, len(ids))
        self.assertIn("| REVIEW-FIX-664-R3 |",
                      (self.root / ".governance/evidence-log.md").read_text(
                          encoding="utf-8"))

    def test_parked_line_guard_refuses_observations_and_blocked_receipts(self):
        parked_at = "2026-12-19T08:00:00"
        self._write_goal_artifact(line_parked={
            "FIX-664:G6": {
                "handoff": {"handoff_id": "h1", "trigger_id": "t1",
                            "trigger_review": "REVIEW-FIX-664-R2",
                            "parked_at": parked_at},
                "parked_at": parked_at, "trigger_id": "t1",
            }})
        refused = self._register("APPROVED", round_n=0)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"), refused)
        self.assertIn("goal-bridge --action path-switch --line-key",
                      refused["error"])
        self.assertFalse((self.root / ".governance/review-FIX-664-R0.md")
                         .exists())
        self.assertEqual([], self._review_events())
        blocked = self._register("BLOCKED", round_n=1, awaiting_user=True)
        self.assertEqual("line_parked",
                         (blocked.get("details") or {}).get("cause_key"), blocked)

    def test_parked_line_guard_allows_no_artifact_and_refuses_unreadable(self):
        # No goal artifact: no target line — the guard passes.
        allowed = self._register("APPROVED", round_n=0)
        self.assertNotIn("error", allowed, allowed)
        # A later line-path record after parked_at re-opens the line.
        self._write_goal_artifact(line_parked={
            "FIX-664:G6": {
                "handoff": {"handoff_id": "h1", "trigger_id": "t1",
                            "parked_at": "2026-12-19T08:00:00"},
                "parked_at": "2026-12-19T08:00:00", "trigger_id": "t1",
            }}, line_paths={"FIX-664:G6": [
                {"path_id": "p1", "recorded_at": "2026-12-19T09:00:00"}]})
        reopened = self._register("NEEDS_CHANGE", round_n=1)
        self.assertNotIn("error", reopened, reopened)
        # An unreadable artifact cannot prove the line is open: fail closed.
        artifact_path = self.root / ".governance" / "goal-bridge" / "bridge-goal.json"
        artifact_path.write_text("{not json", encoding="utf-8")
        refused = self._register("APPROVED", round_n=2)
        self.assertEqual("command_refused", refused.get("code"), refused)
        self.assertEqual("line_parked_unverified",
                         (refused.get("details") or {}).get("cause_key"), refused)
        self.assertIn("no conclusion", refused["error"])

    def test_task_level_parked_row_requires_a_whole_cell_task_match(self):
        """N-8: the task cell is compared whole — FIX-664-1 is not FIX-664."""
        log = self.root / ".governance/evidence-log.md"
        log.write_text(
            "| EVD-1 | FIX-664-1 | 换路径-停放 | another task's row | "
            "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n",
            encoding="utf-8")
        self.assertNotIn("error", self._register("APPROVED", round_n=0))
        log.write_text(
            "| EVD-2 | FIX-664 | 换路径-停放 | this task's row | "
            "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n",
            encoding="utf-8")
        refused = self._register("APPROVED", round_n=1)
        self.assertEqual("command_refused", refused.get("code"), refused)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)

    # ── rule 3: record-only BLOCKED line declaration ───────────────────────
    def test_record_only_blocked_requires_a_derivable_line(self):
        refused = self._register("BLOCKED", round_n=0, unit_id=None,
                                 bind_files=[])
        self.assertEqual(refused.get("code"), "record_only_unbound", refused)
        self.assertIn("a record-only BLOCKED must name the review line",
                      refused["error"])

        self._append_gate_event(0)
        allowed = self._register("BLOCKED", round_n=1, unit_id=None)
        self.assertNotIn("error", allowed, allowed)
        self.assertEqual(allowed["line"], {
            "task": self.TASK, "unit": None, "gate": "G6",
            "source": "implicit"})
        # P11 (FIX-706/FIX-719): this record-only BLOCKED row has no native
        # gate binding in its ledger transaction, so the shared writer/checker
        # rule expects — in the gate cell (the old fixture encoded pre-fix G6).
        self.assertIn("| — | BLOCKED |",
                      (self.root / ".governance/evidence-log.md")
                      .read_text(encoding="utf-8"))

        self._append_gate_event(2, gate="G7")
        refused = self._register("BLOCKED", round_n=3, unit_id=None)
        self.assertEqual(refused.get("code"), "record_only_unbound", refused)

        refused = self._register("BLOCKED", round_n=4, unit_id="ghost-unit",
                                 bind_files=[])
        self.assertEqual(refused.get("code"), "record_only_unbound", refused)
        self.assertIn("no current or recorded gate", refused["error"])

    def test_record_only_blocked_refuses_a_unit_owned_by_another_task(self):
        from loop_workflow import start
        start(self.root, unit_id="unit-b", task="FIX-999", tier="inner",
              goal="Foreign unit", acceptance="Foreign acceptance")
        refused = self._register("BLOCKED", round_n=0, unit_id="unit-b",
                                 bind_files=[])
        self.assertEqual(refused.get("code"), "record_only_unbound", refused)
        self.assertIn("no current or recorded gate", refused["error"])

    def test_record_only_blocked_refuses_a_foreign_task_ledger_receipt(self):
        self._append_gate_event(0, task_id="FIX-999", unit="ghost-unit",
                                gate="G6")
        refused = self._register("BLOCKED", round_n=1, unit_id="ghost-unit",
                                 bind_files=[])
        self.assertEqual(refused.get("code"), "record_only_unbound", refused)
        self.assertIn("no current or recorded gate", refused["error"])

    def test_completed_unit_falls_back_to_its_last_gate_bound_receipt(self):
        import json
        from loop_workflow import runtime_path
        self._append_gate_event(0, gate="G6")
        path = runtime_path(self.root)
        state = json.loads(path.read_text(encoding="utf-8"))
        unit = next(u for u in state["flow_units"]
                    if u["flow_unit_id"] == self.TASK)
        # A valid completed unit: its own gate G7 passed with an evidenced
        # exit; the ledger's last gate-bound receipt is still G6.
        unit["runtime_status"] = "completed"
        unit["loop_state"]["active_loop"] = False
        unit["loop_state"]["last_gate_result"] = "APPROVED"
        unit["gate_state"].update({
            "gate_id": "G7", "status": "passed",
            "last_result": "APPROVED",
            "evidence_refs": ["review-FIX-664-R0.md"]})
        unit["gate_history"] = [{
            "gate": "G7", "tier": "inner", "iteration": 0,
            "result": "APPROVED",
            "evidence_ref": "review-FIX-664-R0.md",
            "actor": "Code Reviewer", "cas_version": 0,
            "decision": "exit"}]
        path.write_text(json.dumps(state, ensure_ascii=False),
                        encoding="utf-8")
        allowed = self._register("BLOCKED", round_n=1, unit_id=self.TASK,
                                 bind_files=[])
        self.assertNotIn("error", allowed, allowed)
        self.assertEqual(allowed["line"]["gate"], "G6")
        self.assertEqual(allowed["line"]["source"], "unit")
        # P11 (FIX-706/FIX-719): the record-only BLOCKED registration above
        # has no native gate binding in its ledger transaction, so the shared
        # writer/checker rule expects — in the gate cell (pre-fix G6 was the
        # old fixture's assumption).
        self.assertIn("| — | BLOCKED |",
                      (self.root / ".governance/evidence-log.md")
                      .read_text(encoding="utf-8"))

    def test_existing_record_refused_before_the_line_hooks(self):
        # FIX-690 K2: the C5 reopen rule is gone; the existing-record
        # refusal still precedes the best-effort line hooks, and no F-02
        # sheet fixture is involved any more (K-07: F-02 must not be
        # constructed by this branch's tests).
        self._register("APPROVED", round_n=0)
        before = [event["payload"]["review_id"]
                  for event in self._review_events()]
        replay = self._register("APPROVED", round_n=0)
        self.assertEqual(replay.get("code"), "review_record_exists", replay)
        self.assertNotEqual(replay.get("code"), "degraded_line_closed")
        self.assertEqual(
            [event["payload"]["review_id"] for event in self._review_events()],
            before)

    # ── rule 4: requested binding vs. derived line ─────────────────────────
    def test_requested_gate_or_unit_must_match_the_native_binding(self):
        # A real review_binding filters candidates by --unit/--gate, so the
        # disagreement is a defensive consistency check: mock the binding to
        # pin the refusal shape (the real runtime shape cannot produce it).
        import loop_workflow
        report = self._report("APPROVED", 0)
        for binding in (
                {"unit": "other-unit", "gate": "G6",
                 "iteration": 0, "attempt": 0},
                {"unit": self.TASK, "gate": "G7",
                 "iteration": 0, "attempt": 0}):
            with self.subTest(binding=binding):
                with mock.patch.object(loop_workflow, "review_binding",
                                       return_value=binding):
                    refused = review_record.write_review_record(
                        root=self.root, task_id=self.TASK, round_n=0,
                        result="APPROVED", report_path=report,
                        reviewer="Code Reviewer", unit_id=self.TASK,
                        gate_id="G6", require_loop=True)
                self.assertEqual(refused.get("code"), "line_conflict", refused)
                self.assertIn("loop status", refused["error"])

    def test_multi_line_observation_without_a_unit_is_unbound(self):
        self._append_gate_event(0, gate="G6")
        self._append_gate_event(1, gate="G7")
        refused = self._register("APPROVED", round_n=2, unit_id=None,
                                 bind_files=[])
        self.assertEqual(refused.get("code"), "line_unbound", refused)
        self.assertIn("multiple review lines", refused["error"])

    def test_single_line_observation_binds_implicitly(self):
        self._append_gate_event(0)
        allowed = self._register("APPROVED", round_n=1, unit_id=None,
                                 bind_files=[])
        self.assertNotIn("error", allowed, allowed)
        self.assertEqual(allowed["line"], {
            "task": self.TASK, "unit": None, "gate": "G6",
            "source": "implicit"})

    def test_m0_fixture_keeps_the_segment_rework_caliber(self):
        fixture = json.loads((_INFRA_DIR / "fixtures/m0/task_transitions.json")
                             .read_text(encoding="utf-8"))
        text = fixture["transition_grounding"]["review->blocked"]
        self.assertIn("第 4 次 NEEDS_CHANGE", text)
        self.assertIn("段内退改计数达到上限+1", text)
        self.assertNotIn("round>3", text)

    def test_review_record_still_has_no_chain_option(self):
        completed = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"),
             "review-record", "--project-root", str(self.root),
             "--task", self.TASK, "--round", "0", "--result", "APPROVED",
             "--report", "report.md", "--chain", "G6"],
            capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("unrecognized arguments", completed.stderr)
        self.assertIn("--chain", completed.stderr)


class ReviewRecordCliTests(unittest.TestCase):
    """CLI integration: verify_workflow review-record (thin entry)."""

    def test_cli_writes_record_in_fixture_project_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".governance").mkdir()
            report = root / "report.md"
            report.write_text("# report\n**审查结论**: **APPROVED**\n", encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                 "review-record", "--project-root", str(root),
                 "--task", "FIX-236", "--round", "0", "--result", "APPROVED",
                 "--report", str(report), "--reviewer", "Code Reviewer Noether"],
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertFalse(payload["wiring"]["wired"])
            self.assertFalse((root / ".governance" / "flow-unit-runtime.json").exists())
            self.assertEqual(payload["review_id"], "REVIEW-FIX-236-R0")
            self.assertEqual(payload["artifacts"], {
                "report": str(report),
                "record": payload["review_file"],
                "evidence_id": payload["review_id"],
                "gate_applied": False,
            })
            self.assertTrue(any(payload["review_id"] in note for note in payload["notes"]))
            self.assertTrue((root / ".governance" / "review-FIX-236-R0.md").is_file())
            self.assertIn(
                "REVIEW-FIX-236-R0",
                (root / ".governance" / "evidence-log.md").read_text(encoding="utf-8"),
            )


class ReviewRecordOverwriteGuardTests(unittest.TestCase):
    """FIX-289⑤ — 同 task+round 记录存在性守卫（P7 数据破坏防护）.

    Bug contract (FIX-281⑤ defect, REL-073 same-number overwrite near-miss):
    ``write_review_record`` used to overwrite an existing
    ``review-{task}-R{n}.md`` silently. Guard contract:

    - default → reject with an error dict (fail-closed: no file overwrite,
      no evidence row appended, existing record byte-identical);
    - ``force=True`` → deliberate overwrite WITH an audit trail: the previous
      record is backed up beside the record
      (``review-{task}-R{n}.pre-<ts>.md``), the new record carries a
      ``force_overwrite`` marker naming the backup, and the summary reports
      both.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="rro_")
        self.root = Path(self.tmpdir)
        (self.root / ".governance").mkdir()
        _prepare_review_repository(self.root)
        self.gov = self.root / ".governance"
        self.review_file = self.gov / "review-FIX-236-R0.md"
        self.evidence_log = self.gov / "evidence-log.md"

    def _write(self, **overrides):
        kwargs = {
            "task_id": "FIX-236",
            "round_n": 0,
            "result": "APPROVED",
            "report_path": str(self.root / "report.md"),
            "reviewer": "Code Reviewer Noether",
            "root": self.root,
        }
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)

    def _review_row_count(self):
        return self.evidence_log.read_text(encoding="utf-8").count(
            "| REVIEW-FIX-236-R0 |")

    def test_duplicate_task_round_rejected_by_default_without_overwrite(self):
        first = self._write()
        self.assertFalse(first.get("error"))
        original = self.review_file.read_text(encoding="utf-8")
        self.assertIn("**审查结论**: **APPROVED**", original)
        # Same task+round again — must NOT silently replace the record.
        second = self._write(result="NEEDS_CHANGE")
        self.assertIn("error", second)
        self.assertEqual(
            self.review_file.read_text(encoding="utf-8"), original,
            "existing task+round record was overwritten")
        self.assertIn("APPROVED", original)
        # The rejected write must not leak a duplicate evidence row.
        self.assertEqual(self._review_row_count(), 1)

    def test_rejection_error_names_record_and_force_escape_hatch(self):
        self._write()
        second = self._write()
        self.assertIn("error", second)
        self.assertIn(str(self.review_file), second["error"])
        self.assertIn("force", second["error"])

    def test_force_overwrites_with_backup_and_marker(self):
        self._write()
        original = self.review_file.read_text(encoding="utf-8")
        summary = self._write(result="NEEDS_CHANGE", force=True)
        self.assertFalse(summary.get("error"))
        self.assertTrue(summary["force_overwrite"])
        backup = Path(summary["previous_record_backup"])
        self.assertTrue(backup.is_file())
        # 留痕 1: the previous record is preserved byte-for-byte.
        self.assertEqual(backup.read_text(encoding="utf-8"), original)
        new_text = self.review_file.read_text(encoding="utf-8")
        self.assertIn("**审查结论**: **NEEDS_CHANGE**", new_text)
        # 留痕 2: the new record marks the overwrite and names the backup.
        self.assertIn("force_overwrite", new_text)
        self.assertIn(backup.name, new_text)

    def test_force_chain_preserves_every_previous_record(self):
        self._write()
        v1 = self.review_file.read_text(encoding="utf-8")
        first = self._write(result="NEEDS_CHANGE", force=True)
        self.assertFalse(first.get("error"))
        v2 = self.review_file.read_text(encoding="utf-8")
        second = self._write(result="APPROVED", force=True)
        self.assertFalse(second.get("error"))
        backups = sorted(self.gov.glob("review-FIX-236-R0.pre-*.md"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), v1)
        self.assertEqual(backups[1].read_text(encoding="utf-8"), v2)
        self.assertIn("**审查结论**: **APPROVED**",
                      self.review_file.read_text(encoding="utf-8"))

    def test_identical_force_projections_resolve_across_hot_and_cold_evidence(self):
        from review_identity import AggregateReviews

        for verdict, force in (("APPROVED", False), ("NEEDS_CHANGE", True), ("APPROVED", True)):
            result = self._write(result=verdict, force=force)
            self.assertFalse(result.get("error"), result)
        initial = self.evidence_log.read_bytes()
        rows = [line for line in initial.splitlines(keepends=True)
                if line.startswith(b"| REVIEW-FIX-236-R0 |")]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0].strip(), rows[2].strip())
        archive = self.gov / "archive" / "evidence" / "evidence-review-v0.90.0-0.90.0.md"
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b"# Archive\n\n" + rows[2] + rows[1])
        self.evidence_log.write_bytes(rows[0])

        aggregate = AggregateReviews(self.gov)
        self.assertEqual(aggregate.issues, [])
        current, = aggregate.current
        self.assertEqual(current.candidate.event["transaction_id"], result["ledger"]["transaction_id"])
        self.assertEqual([entry.file.verdict for entry in (*current.history, current)],
                         ["APPROVED", "NEEDS_CHANGE", "APPROVED"])
        self.assertEqual(len({entry.row.location for entry in (*current.history, current)}), 3)

    def test_force_chain_rejects_missing_extra_or_altered_evidence(self):
        from authority_ledger import ledger_paths
        from review_identity import AggregateReviews

        for verdict, force in (("APPROVED", False), ("NEEDS_CHANGE", True), ("APPROVED", True)):
            result = self._write(result=verdict, force=force)
            self.assertFalse(result.get("error"), result)
        initial = self.evidence_log.read_bytes()
        repeat = next(line for line in initial.splitlines(keepends=True)
                      if line.startswith(b"| REVIEW-FIX-236-R0 |"))
        altered = repeat.replace(b"APPROVED", b"ABORTED")
        for content, reason in (
            (initial + repeat, "multiple physical matches"),
            (initial.replace(repeat, b"", 1), "missing physical matches"),
            (initial + altered, "has no verified force transaction"),
            (initial.replace(repeat, altered, 1), "missing physical matches"),
        ):
            with self.subTest(reason=reason):
                self.evidence_log.write_bytes(content)
                aggregate = AggregateReviews(self.gov)
                self.assertEqual(aggregate.current, [])
                self.assertIn(reason, aggregate.issues[0]["reason"])

        self.evidence_log.write_bytes(initial)
        backup = Path(result["previous_record_backup"])
        original_backup = backup.read_bytes()
        changed_backup = re.sub(
            rb"(?m)(- force_overwrite: previous record preserved at )[^\r\n]+",
            rb"\1" + backup.name.encode(), original_backup)
        self.assertNotEqual(changed_backup, original_backup)
        backup.write_bytes(changed_backup)
        aggregate = AggregateReviews(self.gov)
        self.assertEqual(aggregate.current, [])
        self.assertIn("cyclic force evidence", aggregate.issues[0]["reason"])
        backup.write_bytes(original_backup)

        ledger = ledger_paths(self.gov)[1]
        original_ledger = ledger.read_bytes()
        ledger.write_bytes(original_ledger.replace(b"NEEDS_CHANGE", b"ABORTED", 1))
        aggregate = AggregateReviews(self.gov)
        self.assertEqual(aggregate.current, [])
        self.assertIn("review ledger integrity check failed", aggregate.issues[0]["reason"])
        ledger.write_bytes(original_ledger)

        backup.unlink()
        aggregate = AggregateReviews(self.gov)
        self.assertEqual(aggregate.current, [])
        self.assertIn("cannot verify", aggregate.issues[0]["reason"])

    def test_force_chain_requires_separate_transactions(self):
        from authority_ledger import _read_events_raw, ledger_paths
        from review_identity import ReviewIdentities

        self.assertFalse(self._write().get("error"))
        self.assertFalse(self._write(result="NEEDS_CHANGE", force=True).get("error"))
        events, integrity = _read_events_raw(ledger_paths(self.gov)[1])
        self.assertTrue(integrity["ok"], integrity)
        original, replacement = [event for event in events if event["kind"] == "review_recorded"]
        replacement["transaction_id"] = original["transaction_id"]
        identities = ReviewIdentities(self.root, events)
        with self.assertRaisesRegex(ValueError, "distinct transaction_id"):
            identities.resolve("REVIEW-FIX-236-R0", task="FIX-236")

    def test_single_review_cannot_use_a_duplicate_row_without_another_transaction(self):
        from review_identity import AggregateReviews

        result = self._write()
        self.assertFalse(result.get("error"), result)
        data = self.evidence_log.read_bytes()
        self.evidence_log.write_bytes(data + data)
        aggregate = AggregateReviews(self.gov)
        self.assertEqual(aggregate.current, [])
        self.assertIn("multiple physical matches", aggregate.issues[0]["reason"])

    def test_force_on_fresh_record_is_plain_write(self):
        summary = self._write(force=True)
        self.assertFalse(summary.get("error"))
        self.assertNotIn("force_overwrite", summary)
        self.assertNotIn("force_overwrite",
                         self.review_file.read_text(encoding="utf-8"))
        self.assertEqual(
            len(list(self.gov.glob("review-FIX-236-R0.pre-*.md"))), 0)

    def test_cli_duplicate_round_fails_closed_exit_2(self):
        # No --force on this command line: a duplicate task+round must
        # exit 2 (fail-closed) without touching the record. --force is
        # effective on the command line only with --record-only (REL-108 S4).
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".governance").mkdir()
            report = root / "report.md"
            report.write_text("# report\n", encoding="utf-8")
            base_cmd = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                        "review-record", "--project-root", str(root),
                        "--task", "FIX-236", "--round", "0",
                        "--report", str(report)]
            first = subprocess.run(base_cmd + ["--result", "APPROVED"],
                                   capture_output=True, text=True,
                                   encoding="utf-8", timeout=60)
            self.assertEqual(first.returncode, 0, first.stderr)
            before = (root / ".governance" / "review-FIX-236-R0.md").read_text(
                encoding="utf-8")
            second = subprocess.run(base_cmd + ["--result", "NEEDS_CHANGE"],
                                    capture_output=True, text=True,
                                    encoding="utf-8", timeout=60)
            self.assertEqual(second.returncode, 2)
            self.assertIn("error", second.stdout)
            self.assertEqual(
                (root / ".governance" / "review-FIX-236-R0.md").read_text(
                    encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
