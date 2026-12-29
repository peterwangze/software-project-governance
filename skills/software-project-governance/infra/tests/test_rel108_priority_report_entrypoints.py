"""FIX-617 exercises the live priority-report consumers of registered inputs."""

from contextlib import redirect_stdout
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402

from health_review_sections import section_41_priority_inversion
from release_provenance import _provenance_rows_for_governance
from release_readiness import admission
from resolve_entry import read_active_version
from task_priority import parse_task_dependencies
from tests import test_goal_planning


FIXTURE_RELEASE = "9.8.7"


class PriorityReportEntrypointsTests(unittest.TestCase):
    def setUp(self):
        self.project = test_goal_planning.GoalPlanningTests()
        self.project.setUp()
        self.addCleanup(self.project.doCleanups)

    def load_release_rows(self):
        return _provenance_rows_for_governance(governance_dir=self.project.gov)

    def seed_sources(self):
        project = self.project
        project.task_rows(
            f"| P1 | FIX-770 | User plan 〔用户点名〕 | — | {FIXTURE_RELEASE} | ⏳ 待执行 |",
            f"| P2 | FIX-771 | Machine task | FIX-799 | {FIXTURE_RELEASE} | ⏳ 待执行 |",
            f"| P1 | FIX-772 | Repair waits for a registered unit | — | {FIXTURE_RELEASE} | ⏳ 待执行 |",
            f"| P1 | FIX-774 | Repair waits for an intake edge | — | {FIXTURE_RELEASE} | ⏳ 待执行 |",
        )
        archive = project.gov / "archive"
        archive.mkdir()
        (archive / "index.md").write_text(
            "## Task 索引\n| ID | 状态 |\n| FIX-799 | 已完成 |\n", encoding="utf-8")
        records = project.gov / "change-triage"
        records.mkdir()
        for task, source, dependencies in (
            ("FIX-771", "machine-signal", []),
            ("FIX-774", "active-defect", ["FIX-770"]),
        ):
            (records / (task + ".json")).write_text(json.dumps({
                "task_id": task, "demand_source": source, "depends_on": dependencies,
            }), encoding="utf-8")
        for unit, task, extra in (
            ("preflight.scan", "FIX-770", ()),
            ("repair.fixture", "FIX-772", ("--depends-on", "preflight.scan")),
        ):
            project.run_cli("loop", "start", "--unit", unit, "--task", task, "--tier", "inner",
                            "--goal", "Validate a real registered prerequisite",
                            "--acceptance", "The recorded state is visible", *extra)

    def test_release_receives_nonempty_live_report_and_blocks_actual_payload(self):
        self.seed_sources()
        rows = self.load_release_rows()
        by_id = {row["task_id"]: row for row in rows}
        self.assertEqual(by_id["FIX-771"]["bucket"], "recommended")
        self.assertEqual(by_id["FIX-771"]["demand_source"], "machine-signal")
        self.assertEqual(by_id["FIX-772"]["bucket"], "blocked")
        self.assertEqual(by_id["FIX-774"]["bucket"], "blocked")
        output = io.StringIO()
        with redirect_stdout(output):
            n = section_41_priority_inversion(self.load_release_rows)
        self.assertEqual(n, 0)
        self.assertIn("Rows judged: 4 (labeled: 3", output.getvalue())
        self.assertIn("[PASS]", output.getvalue())
        details, issues = {}, []
        admission(details, issues, FIXTURE_RELEASE, rows)
        result = details["provenance_release_gate"]
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["machine_signal_payload"], ["FIX-771"])
        self.assertEqual(result["open_user_named"], ["FIX-770"])

    def test_real_empty_tracker_retains_existing_release_semantics(self):
        self.project.task_rows()
        rows = self.load_release_rows()
        self.assertEqual(rows, [])
        output = io.StringIO()
        with redirect_stdout(output):
            section_41_priority_inversion(self.load_release_rows)
        self.assertIn("[SKIP]", output.getvalue())
        details, issues = {}, []
        admission(details, issues, FIXTURE_RELEASE, rows)
        self.assertEqual(details["provenance_release_gate"]["status"], "PASS")

    def test_path_shaped_markdown_is_read_as_text_by_native_checks(self):
        project = self.project
        tracker = project.gov / "plan-tracker.md"
        for name in ("decision-log.md", "evidence-log.md"):
            (project.gov / name).write_text("# Fixture\n", encoding="utf-8")
        cli = [sys.executable, "-B", "-X", "utf8",
               str(test_goal_planning._INFRA / "verify_workflow.py"),
               "--project-root", str(project.root)]
        subprocess.run(["git", "init", "--quiet", str(project.root)],
                       env=clean_git_env(),
                       check=True, capture_output=True, timeout=30)
        active = read_active_version()
        self.assertTrue(active)
        for end in ("", "\n"):
            with self.subTest(trailing_newline=bool(end)):
                tracker.write_bytes(("# 参见 docs/backlog.md" + end).encode("utf-8"))
                release = subprocess.run(
                    [*cli, "check-release", "--json", "--version", active, "--skip-execution-gates"],
                    env=clean_git_env(), encoding="utf-8", capture_output=True, timeout=45,
                )
                self.assertTrue(release.stdout, release.stderr)
                gate = json.loads(release.stdout)["details"]["provenance_release_gate"]
                self.assertEqual(gate["status"], "PASS")
                self.assertEqual(gate["machine_signal_payload"], [])

                health = subprocess.run(
                    [*cli, "check-governance", "--scope", "full"],
                    encoding="utf-8", capture_output=True, timeout=45,
                )
                self.assertEqual(health.returncode, 0, health.stderr)
                section = health.stdout.partition("Check 41:")[2].partition("└")[0]
                self.assertIn("[SKIP]", section)

    def test_public_task_parser_preserves_paths_and_markdown_bytes(self):
        self.project.task_rows(
            f"| P1 | FIX-770 | 待核对任务 | — | {FIXTURE_RELEASE} | ⏳ 待执行 |",
        )
        tracker = self.project.gov / "plan-tracker.md"
        for source in (tracker, str(tracker), tracker.read_bytes()):
            with self.subTest(source_type=type(source).__name__):
                self.assertEqual([task.task_id for task in parse_task_dependencies(source)], ["FIX-770"])
        missing = tracker.with_name("missing.md")
        with self.assertRaises(ValueError):
            parse_task_dependencies(str(missing))
        with self.assertRaises(FileNotFoundError):
            parse_task_dependencies(missing)

    def test_goal_cli_uses_registered_unit_and_intake_edges(self):
        project = self.project
        project.bind_and_record()
        project.receipt(menu="FAIL", save="NOT_RUN")
        self.seed_sources()
        project.packets(
            FIX_771=project.link("repair", "menu"),
            FIX_772=project.link("repair", "menu"),
            FIX_774=project.link("repair", "menu"),
        )
        plan = project.plan("--top-n", "3")
        self.assertEqual(plan["state"], "READY")
        self.assertEqual([item["task_id"] for item in plan["recommended_top_n"]], ["FIX-771"])
        self.assertIn("FIX-772: blocked by FIX-770", plan["diagnostics"])
        self.assertIn("FIX-774: blocked by FIX-770", plan["diagnostics"])
