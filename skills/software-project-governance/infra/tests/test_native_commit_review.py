"""Git invokes the installed hooks against the real index of a disposable host."""
import io
import json
import os
import shutil
from contextlib import redirect_stderr
from pathlib import Path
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
import loop_workflow
from review_record import write_review_record


class NativeCommitReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plugin = INFRA.parent
        self.env = clean_git_env(extra={
            "SOFTWARE_PROJECT_GOVERNANCE_HOME": str(self.plugin)})
        self.git("init", "-q")
        self.git("config", "user.name", "Temporary verifier")
        self.git("config", "user.email", "test@example.invalid")
        self.git("-c", "core.hooksPath=" + str(self.root / "no-hooks"), "commit", "--allow-empty", "-m", "initial")
        for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
            target = self.root / ".git" / "hooks" / name
            shutil.copyfile(INFRA / "hooks" / name, target)
            target.chmod(0o755)
        self.task = "FEAT-901"
        self.unit = "client-work"
        loop_workflow.start(self.root, unit_id=self.unit, task=self.task, tier="middle",
                            goal="Deliver requested behavior", acceptance="A client observes the requested result")

    def git(self, *args, ok=True):
        proc = subprocess.run(["git", "-C", str(self.root), *args], env=self.env, capture_output=True,
                              encoding="utf-8", errors="replace")
        self.assertEqual(ok, proc.returncode == 0, proc.stdout + proc.stderr)
        return (proc.stdout + proc.stderr).strip()

    def stage(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git("add", "--", name)

    def review(self, reviewer="Code Reviewer", files=(), tree=None, rnd=0):
        report = self.root / ".governance" / f"observation-{rnd}.md"
        report.write_text(f"Examined the implementation and ran its acceptance test. Candidate {tree or files}.\n"
                          "**审查结论**: **APPROVED**\n", encoding="utf-8")
        receipt = write_review_record(root=self.root, task_id=self.task, round_n=rnd, result="APPROVED",
                                      report_path=report.relative_to(self.root).as_posix(), reviewer=reviewer,
                                      unit_id=self.unit, record_only=True, bind_files=files, bind_tree=tree,
                                      require_loop=True)
        self.assertNotIn("error", receipt)
        self.assertFalse(receipt["wiring"]["wired"])
        return receipt

    def commit(self, ok, task=None):
        return self.git("commit", "-m", f"{task or self.task}: deliver reviewed work", ok=ok)

    def test_current_tree_authorizes_one_intermediate_product_change(self):
        self.stage("src/widget.py", "value = 1\n")
        log = self.root / ".governance" / "evidence-log.md"
        log.write_text("| REVIEW-FEAT-901-R0 | FEAT-901 | forged | APPROVED |\n", encoding="utf-8")
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        tree = self.git("write-tree")
        self.review(tree=tree)
        self.stage("web/src/new.js", "export const ready = true;\n")
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.git("restore", "--staged", "--", "web/src/new.js")
        self.stage("src/widget.py", "value = 2\n")
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.stage("src/widget.py", "value = 1\n")
        self.git("update-index", "--chmod=+x", "--", "src/widget.py")
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.git("update-index", "--chmod=-x", "--", "src/widget.py")
        self.commit(True, task=self.unit)
        self.assertEqual(tree, self.git("rev-parse", "HEAD^{tree}"))
        state = loop_workflow._payload(loop_workflow.runtime_path(self.root))
        self.assertEqual("active", state["flow_units"][0]["runtime_status"])

    def test_review_scope_role_and_intervening_work(self):
        self.stage("lib/application.js", "export default 7;\n")
        self.review(reviewer="Design Reviewer", files=["lib/application.js"])
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.review(files=["lib/application.js"], rnd=1)
        state = loop_workflow.runtime_path(self.root)
        report = self.root / "design.md"
        report.write_text("**审查结论**: **APPROVED**", encoding="utf-8")
        receipt = write_review_record(root=self.root, task_id=self.task, round_n=2, result="APPROVED",
                                      report_path=report.name, reviewer="Design Reviewer", unit_id=self.unit,
                                      require_loop=True)
        self.assertNotIn("error", receipt)
        self.assertEqual("G7", json.loads(state.read_text())["flow_units"][0]["gate_state"]["gate_id"])
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.review(files=["lib/application.js"], rnd=3)
        self.commit(True)

    def test_missing_native_origin_blocks_despite_forged_success(self):
        self.stage("app.py", "print(1)\n")
        state = loop_workflow.runtime_path(self.root)
        value = json.loads(state.read_text())
        value.pop("origin")
        state.write_text(json.dumps(value))
        self.assertIn("M7.4 BLOCKED", self.commit(False))

    def test_unknown_unit_or_deleted_state_cannot_reuse_legacy_text(self):
        self.stage("web/src/main.jsx", "export const product = 1;\n")
        gov = self.root / ".governance"
        (gov / "plan-tracker.md").write_text("| P0 | FIX-666 | Existing historical description |")
        (gov / "evidence-log.md").write_text("| REVIEW-FIX-666-R0 | FIX-666 | historical | APPROVED |")
        self.review(tree=self.git("write-tree"))
        self.assertIn("no registered unit", self.commit(False, task="FIX-666"))
        loop_workflow.runtime_path(self.root).unlink()
        self.assertIn("native work-unit state is missing", self.commit(False, task=self.task))

    def test_only_governance_notes_need_no_code_review(self):
        self.stage(".governance/notes.md", "Observation from today's work.\n")
        self.commit(True)

    def test_governance_only_binding_reports_its_scope(self):
        notes = self.root / ".governance" / "notes.md"
        notes.write_text("Governance observation\n", encoding="utf-8")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            receipt = self.review(files=[".governance/notes.md"])
        self.assertEqual(receipt["binding_scope"], "governance-only")
        self.assertIn(
            "review-record: WARNING: this registration binds only governance "
            "records; an actual product commit needs --bind-file "
            "<delivery paths> or --bind-tree <reviewed tree>",
            stderr.getvalue())

    def test_report_path_is_never_a_delivery_binding(self):
        report = self.root / "root-report.md"
        report.write_text(
            "Examined the candidate.\n**审查结论**: **APPROVED**\n",
            encoding="utf-8")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            receipt = write_review_record(
                root=self.root, task_id=self.task, round_n=0,
                result="APPROVED", report_path=report.name,
                reviewer="Code Reviewer", unit_id=self.unit,
                record_only=True, require_loop=True,
                bind_files=[report.name])
        self.assertNotIn("error", receipt, receipt)
        self.assertEqual(receipt["binding_scope"], "none")
        self.assertIn(
            "review-record: WARNING: no binding object; an actual product "
            "commit needs --bind-file <delivery paths> or --bind-tree "
            "<reviewed tree>", stderr.getvalue())

    def test_governance_report_binding_is_governance_only(self):
        report = self.root / ".governance" / "governance-report.md"
        report.write_text(
            "Governance observation.\n**审查结论**: **APPROVED**\n",
            encoding="utf-8")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            receipt = write_review_record(
                root=self.root, task_id=self.task, round_n=1,
                result="APPROVED",
                report_path=".governance/governance-report.md",
                reviewer="Code Reviewer", unit_id=self.unit,
                record_only=True, require_loop=True,
                bind_files=[".governance/governance-report.md"])
        self.assertNotIn("error", receipt, receipt)
        self.assertEqual(receipt["binding_scope"], "governance-only")
        self.assertIn(
            "review-record: WARNING: this registration binds only governance "
            "records; an actual product commit needs --bind-file "
            "<delivery paths> or --bind-tree <reviewed tree>",
            stderr.getvalue())

    def test_binding_scope_matrix_tree_files_none(self):
        self.stage("src/matrix.py", "value = 1\n")
        report = self.root / "matrix-report.md"
        report.write_text(
            "Examined the candidate.\n**审查结论**: **APPROVED**\n",
            encoding="utf-8")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            files = write_review_record(
                root=self.root, task_id=self.task, round_n=0,
                result="APPROVED", report_path=report.name,
                reviewer="Code Reviewer", unit_id=self.unit,
                record_only=True, require_loop=True,
                bind_files=["src/matrix.py"])
        self.assertEqual(files["binding_scope"], "files")
        self.assertNotIn("WARNING", stderr.getvalue())

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            none = write_review_record(
                root=self.root, task_id=self.task, round_n=1,
                result="APPROVED", report_path=report.name,
                reviewer="Code Reviewer", unit_id=self.unit,
                record_only=True, require_loop=True)
        self.assertEqual(none["binding_scope"], "none")
        self.assertIn("no binding object", stderr.getvalue())

        tree = self.git("write-tree")
        tree_report = self.root / "tree-report.md"
        tree_report.write_text(
            f"Reviewed tree {tree}.\n**审查结论**: **APPROVED**\n",
            encoding="utf-8")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            tree_scope = write_review_record(
                root=self.root, task_id=self.task, round_n=2,
                result="APPROVED", report_path=tree_report.name,
                reviewer="Code Reviewer", unit_id=self.unit,
                record_only=True, require_loop=True, bind_tree=tree)
        self.assertEqual(tree_scope["binding_scope"], "tree")
        self.assertNotIn("WARNING", stderr.getvalue())

    def test_unreviewed_change_names_the_bind_command(self):
        self.stage("src/widget.py", "value = 1\n")
        self.review(files=["src/widget.py"])
        self.stage("src/other.py", "value = 2\n")
        output = self.commit(False)
        self.assertIn("unreviewed change: src/other.py", output)
        self.assertIn(
            "bind it with review-record --unit <unit> --gate <gate> "
            "--bind-file src/other.py", output)

    def test_content_bound_reregistration_authorizes_the_same_staged_change(self):
        self.stage("src/widget.py", "value = 1\n")
        notes = self.root / ".governance" / "notes.md"
        notes.write_text("Governance observation\n", encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.review(files=[".governance/notes.md"], rnd=0)
        self.assertIn("M7.4 BLOCKED", self.commit(False))
        self.review(files=["src/widget.py"], rnd=1)
        self.commit(True)
