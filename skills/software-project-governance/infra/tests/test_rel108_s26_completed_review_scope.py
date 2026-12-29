"""S26 checks consume the same project completion facts and selected date cell."""

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
INFRA = _HERE.parent
for _path in (str(_HERE), str(INFRA)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402

from checks import review_domain, triage_domain
import governance_archive_data
import governance_check_bindings
from governance_readers import split_governance_table_row
import loop_workflow
import verify_workflow
import workflow_guard_bindings
import workflow_public_api


# The project adoption boundary is historical and independent of the installed version.
BEFORE_S26 = "0.102.0"
FIRST_S26 = "0.102.1"


class CompletedReviewScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.plan = self.gov / "plan-tracker.md"
        self.plan.write_text(
            "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |\n"
            "|---|---|---|---|---|---|---|\n"
            "| P1 | FIX-5 | first | FIX | 1 | test | 已完成 |\n"
            "| P1 | FIX-555 | 描述中已完成 | FIX | 1 | test | 进行中 |\n"
            "| P1 | FIX-601 | canonical | FIX | 1 | test | ✅ |\n"
            "| P1 | FIX-602 | canonical | FIX | 1 | test | committed 〔op-" + "a" * 32 + "〕 |\n",
            encoding="utf-8",
        )

    def completed(self):
        return governance_archive_data.parse_completed_task_ids(plan_path=self.plan)

    def test_live_states_and_both_archive_sources_reach_public_readers(self):
        archive = self.gov / "archive"
        (archive / "tasks").mkdir(parents=True)
        (archive / "index.md").write_text(
            "## Task 索引\n| Task ID | 状态 | 版本 | 归档文件 |\n|---|---|---|---|\n"
            "| FIX-603 | 已完成 | 1 | tasks/refs.md |\n"
            "| FIX-555 | 已完成 | 1 | tasks/refs.md |\n",
            encoding="utf-8",
        )
        (archive / "tasks/refs.md").write_text(
            "| ID | 事项 | 优先级 | 需求 | 目标 | 时间 | 输出 | 判据 | 责任人 | 状态 |\n"
            "|---|---|---|---|---|---|---|---|---|---|\n"
            "| FIX-604 | detail only | P0 | — | — | — | — | — | — | 已完成 |\n",
            encoding="utf-8",
        )
        expected = {"FIX-5", "FIX-601", "FIX-602", "FIX-603", "FIX-604"}
        other = self.root / "other" / ".governance" / "plan-tracker.md"
        other.parent.mkdir(parents=True)
        other.write_text(self.plan.read_text(encoding="utf-8").replace("FIX-5 ", "FIX-805 "), encoding="utf-8")
        sources = review_domain.ReviewSources()
        with patch.object(sources, "plan_path", return_value=self.plan):
            self.assertEqual(sources.completed_task_ids(), expected)
        with patch.object(verify_workflow, "SAMPLE_PATH", self.plan):
            for read in (
                governance_check_bindings.parse_completed_task_ids,
                workflow_public_api.read_public("parse_completed_task_ids"),
                workflow_guard_bindings._LegacyReviewSources().completed_task_ids,
            ):
                with self.subTest(reader=read):
                    self.assertEqual(read(), expected)
            self.assertEqual(governance_archive_data.parse_completed_task_ids(plan_path=other),
                             {"FIX-805", "FIX-601", "FIX-602"})
        self.assertIs(type(self.completed()), set)

    def test_alternate_hot_plan_does_not_import_the_default_plan(self):
        alternate = self.gov / "alternate-plan.md"
        alternate.write_text(self.plan.read_text(encoding="utf-8").replace("FIX-5 ", "FIX-872 "),
                             encoding="utf-8")
        expected = {"FIX-872", "FIX-601", "FIX-602"}
        self.assertEqual(governance_archive_data.parse_completed_task_ids(plan_path=alternate), expected)
        with patch.object(verify_workflow, "SAMPLE_PATH", alternate):
            self.assertEqual(workflow_public_api.read_public("parse_completed_task_ids")(), expected)
        self.assertIn("FIX-5", self.completed())

    def test_all_units_must_be_complete_and_belong_to_the_task(self):
        (self.root / "result.txt").write_text("ready", encoding="utf-8")

        def declare(unit):
            loop_workflow.start(
                self.root, unit_id=unit, task="FIX-690", tier="inner", goal="Verify saved result",
                acceptance="result.txt contains ready",
                check_command=[sys.executable, "-c", "from pathlib import Path; print(Path('result.txt').read_text())"],
                expect_output="ready",
            )

        declare("first-check")
        self.assertNotIn("FIX-690", self.completed())
        loop_workflow.verify_command(self.root, "first-check")
        self.assertIn("FIX-690", self.completed())
        self.assertNotIn("first-check", self.completed())
        declare("second-check")
        self.assertNotIn("FIX-690", self.completed())
        loop_workflow.verify_command(self.root, "second-check")
        self.assertIn("FIX-690", self.completed())

        # A journal with a missing runtime is a broken recording, unlike a new project.
        loop_workflow.runtime_path(self.root).unlink()
        with self.assertRaises(ValueError):
            self.completed()

    def test_missing_plan_and_valid_empty_runtime_differ_from_corrupt_runtime(self):
        self.assertIn("FIX-5", self.completed())
        runtime = loop_workflow.runtime_path(self.root)
        empty = loop_workflow._payload(runtime)
        self.assertEqual(empty["flow_units"], [])
        runtime.write_text(json.dumps(empty), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "non-empty list"):
            self.completed()
        runtime.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.completed()
        runtime.write_text("{", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.completed()
        self.plan.unlink()
        with self.assertRaises(FileNotFoundError):
            self.completed()


class EvidenceDateCellTests(unittest.TestCase):
    def test_selected_cell_uses_first_match_and_calendar_validation(self):
        for cell, expected in (
            ("dated 2024-02-29 or 2026-03-01", date(2024, 2, 29)),
            ("2026-02-30 then 2026-03-01", None),
            ("—", None),
        ):
            with self.subTest(cell=cell):
                self.assertEqual(triage_domain._date_from_evidence_cell(cell), expected)

    def test_check32_retains_its_original_position_membership_and_order(self):
        basis = "`a|b`"
        row = "| EVD-1 | FIX-555 | 产品代码 | 说明 | {} | skills/a.py | {} | {} | — | — |"
        ordinary = row.format("basis", "Dev", "2026-12-01")
        with_pipe = row.format(basis, "Dev", "2026-12-02")
        dated_actor = row.format(basis, "Dev 2026-12-03", "2026-11-30")
        text = "\n".join([dated_actor, with_pipe, ordinary, ordinary, row.format("basis", "Dev", "2026-02-30")])
        self.assertEqual(triage_domain._evidence_dates_by_task(text, "FIX-5"),
                         [date(2026, 12, 1), date(2026, 12, 1), date(2026, 12, 3)])
        for full_row, expected in ((with_pipe, date(2026, 12, 2)), (dated_actor, date(2026, 11, 30))):
            self.assertEqual(triage_domain._date_from_evidence_cell(split_governance_table_row(full_row)[8]),
                             expected)


class ProductEvidenceWindowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.gov = self.project / ".governance"
        self.gov.mkdir()
        self.plan = self.gov / "plan-tracker.md"
        self.evd = self.gov / "evidence-log.md"
        self.header = "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |\n|---|---|---|---|---|---|---|\n"
        self.plan.write_text(self.header + self.task("FIX-5") + self.task("FIX-555"), encoding="utf-8")
        self.start = date(2026, 12, 1)

    def task(self, task, priority="P0", status="已完成"):
        return f"| {priority} | {task} | actual | FIX | 1 | validate | {status} |\n"

    def evidence(self, number, task, day, kind="产品代码", actor="Developer", basis="basis"):
        return f"| EVD-{number} | {task} | {kind} | 说明 | {basis} | skills/a infra/b | {actor} | {day} | — | — |\n"

    def review(self):
        with patch.object(verify_workflow, "SAMPLE_PATH", self.plan), patch.object(
                verify_workflow, "EVIDENCE_PATH", self.evd):
            return verify_workflow.check_agent_team_review()

    def activation(self, evidence=None):
        from governance_archive_data import expand_task_ids
        from task_priority import read_task_rows, task_row_is_completed
        from team_activation import check_agent_activation
        return check_agent_activation(
            evidence_path=evidence or self.evd, plan_path=self.plan,
            split_governance_table_row=split_governance_table_row,
            expand_task_ids=expand_task_ids, read_task_rows=read_task_rows, is_completed=task_row_is_completed)

    def test_actual_date_cell_full_task_and_scope_disclosures(self):
        code = chr(96) + "a|b" + chr(96)
        self.evd.write_text(
            self.evidence(1, "FIX-5", "2026-11-30", actor="Developer 2026-12-20", basis=code)
            + self.evidence(2, "FIX-5", "2026-12-03", kind="审查")
            + self.evidence(3, "FIX-5", "2026-02-30")
            + self.evidence(4, "FIX-555", "2026-12-01", basis=code)
            + self.evidence(5, "FIX-555", "—")
            + self.evidence(6, "FIX-555 / FIX-5", "2026-12-01")
            + self.evidence(7, "FIX-999", "2026-12-01"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.review()
        self.assertEqual(result["review_gap_tasks"], ["FIX-555"])
        self.assertEqual(result["product_code_completed_tasks_in_scope"], 1)
        self.assertEqual(result["product_code_completed_tasks_out_of_scope"], 1)
        self.assertEqual(result["out_of_scope_unreviewed"], 1)
        self.assertEqual(result["undated_product_rows"], 2)
        self.assertEqual(result["unattributed_product_rows"], 1)
        self.assertEqual(result["product_code_evidence_hits"], 6)

    def test_archived_p0_hot_only_activation_and_explicit_evidence_override(self):
        cold = self.gov / "archive"
        (cold / "tasks").mkdir(parents=True)
        (cold / "evidence").mkdir()
        (cold / "index.md").write_text("## Task 索引\n| Task ID | 状态 | 版本 | 归档文件 |\n"
            "|---|---|---|---|\n| FIX-710 | 已完成 | 1 | tasks/old.md |\n", encoding="utf-8")
        (cold / "tasks/old.md").write_text(
            "| ID | 事项 | 优先级 | 需求 | 目标 | 时间 | 输出 | 判据 | 责任人 | 状态 |\n"
            "|---|---|---|---|---|---|---|---|---|---|\n"
            "| FIX-710 | item | P0 | — | — | — | — | — | — | 已完成 |\n"
            "| FIX-711 | item | P0 | — | — | — | — | — | — | 已完成 |\n", encoding="utf-8")
        self.plan.write_text(self.header, encoding="utf-8")
        (cold / "evidence/old.md").write_text(self.evidence(1, "FIX-711", "2026-12-01"), encoding="utf-8")
        self.evd.write_text(self.evidence(2, "FIX-710", "2026-12-01") + self.evidence(
            3, "FIX-710", "2026-11-01", "影响分析"), encoding="utf-8")
        override = self.gov / "separate-evidence.md"
        override.write_text(self.evd.read_text(encoding="utf-8").replace("影响分析 | 说明 | basis | skills/a infra/b | Developer",
            "影响分析 | 说明 | basis | skills/a infra/b | Analyst"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            self.assertEqual(self.review()["review_gap_tasks"], ["FIX-710", "FIX-711"])
            self.assertEqual(self.activation()["bypassed_tasks"], ["FIX-710"])
            self.assertEqual(self.activation(override)["analyst_activated"], 1)
            self.assertEqual(self.activation(override)["total_p0_cross_layer"], 1)

    def test_activation_counts_grouped_analysis_in_date_and_task_order(self):
        task_ids = ("FIX-206", "FIX-204", "FIX-203", "FIX-201", "FIX-205", "FIX-202")
        self.plan.write_text(self.header + "".join(map(self.task, task_ids)), encoding="utf-8")
        self.evd.write_text(
            "".join(self.evidence(index, task, "2026-12-03" if task != "FIX-206" else "2026-11-30")
                    for index, task in enumerate(task_ids[:5], 1))
            + self.evidence(6, "FIX-202", "2026-12-03").replace("skills/a infra/b", "skills/a")
            + self.evidence(7, "FIX-203, FIX-201", "2026-11-29", "影响分析")
            + self.evidence(8, "FIX-204", "2026-12-02", "影响分析").replace("说明", "Architect: 核对")
            + self.evidence(9, "FIX-206", "2026-11-29", "影响分析"), encoding="utf-8")

        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.activation()
        self.assertEqual(result["total_p0_cross_layer"], 4)
        self.assertEqual(result["analyst_activated"], 1)
        self.assertEqual(result["analyst_bypassed"], 2)
        self.assertEqual(result["bypassed_tasks"], ["FIX-201", "FIX-203"])
        self.assertEqual(result["out_of_scope_analyst_bypassed"], 1)
        self.assertEqual(result["reason"],
                         "2 P0 cross-layer task(s) with impact analysis but no Analyst (6 task rows read)")

    def test_only_incomplete_product_hits_remain_available_for_disclosure(self):
        self.plan.write_text(self.header + self.task("FIX-8", status="进行中"), encoding="utf-8")
        self.evd.write_text(self.evidence(1, "FIX-8", "2026-12-01"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.review()
        self.assertEqual(result["product_code_evidence_hits"], 1)
        self.assertEqual(result["product_code_completed_tasks_in_scope"], 0)
        self.assertEqual(result["product_code_completed_tasks_out_of_scope"], 0)


    def test_bootstrap_counts_and_disclosure_match_the_review_window(self):
        import bootstrap_aggregate as bootstrap
        import time

        kwargs = dict(host_root=self.project, envelope={"active_version": "0.1.0", "scenario_hint": "C"},
                      budget_ms=3000, profile="standard")
        inside = "product_code_completed_tasks_in_scope"
        outside = "product_code_completed_tasks_out_of_scope"
        for status, day, contents, expected, idle in (
                ("已完成", "2026-11-30", True, (0, 1), True),
                ("进行中", "2026-12-01", True, (0, 0), True),
                ("已完成", "2026-12-01", True, (1, 0), False),
                ("已完成", "2026-12-01", False, (0, 0), False)):
            self.plan.write_text(self.header + self.task("FIX-8", status=status), encoding="utf-8")
            self.evd.write_text(self.evidence(1, "FIX-8", day) if contents else "", encoding="utf-8")
            with self.subTest(status=status, day=day, contents=contents), patch.object(
                    review_domain, "S26_RELEASE_UTC_DATE", self.start):
                result = bootstrap._build_payload(started=time.monotonic(), **kwargs)
                project = result["project"]
                self.assertEqual((project.get(inside), project.get(outside)), expected)
                self.assertNotIn("product_code_evidence_hits", project)
                self.assertEqual("有产品代码证据" in bootstrap.format_text(result), idle)

    def test_check_outputs_distinguish_historical_gaps_and_preserve_unknown_reason(self):
        import contextlib
        import io
        from types import SimpleNamespace
        import health_review_sections as sections
        import host_validation_cli

        self.plan.write_text(self.header + self.task("FIX-5"), encoding="utf-8")
        self.evd.write_text(self.evidence(1, "FIX-5", "2026-11-30") +
                            self.evidence(2, "FIX-5", "2026-11-29", "影响分析"), encoding="utf-8")
        def rendered():
            command, health = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(command):
                host_validation_cli.cmd_check_agent_team(SimpleNamespace(fail_on_issues=False),
                    check_agent_team_review=self.review, check_agent_activation=self.activation)
            with contextlib.redirect_stdout(health):
                sections.section_19_team_review(self.review)
                sections.section_20_agent_activation(self.activation)
            return command.getvalue(), health.getvalue()

        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            for text in rendered():
                self.assertIn("范围外 1", text)
                self.assertIn("缺独立审查 1", text)
                self.assertIn("缺 Analyst 1", text)

        failure = "无法核实本项目工作流版本采用历史：git returned 128"
        with patch.object(review_domain, "_project_review_effective_date", return_value=(None, failure)):
            for text in rendered():
                self.assertIn(failure, text.split("Check 20")[0])
                self.assertIn(failure, text.split("Check 20")[1])
                self.assertIn("FIX-5", text.split("Check 20")[0])

    def test_adoption_uses_first_committed_crossing_and_project_calendar(self):
        import os
        import subprocess

        def git(*argv, **kwargs):
            overrides = kwargs.pop("env", None)
            env = clean_git_env()
            if overrides:
                env.update(overrides)
            return subprocess.run(["git", *argv], cwd=self.project, env=env,
                                  check=True, capture_output=True, **kwargs)

        git("init", "-q")
        git("config", "user.name", "Scope fixture")
        git("config", "user.email", "scope@example.invalid")
        for version, timestamp in ((BEFORE_S26, "2026-11-20T23:00:00-05:00"),
                                   (FIRST_S26, "2026-12-06T00:15:00+09:00"),
                                   ("9.8.7", "2026-12-14T14:00:00+09:00")):
            self.plan.write_text("## 项目配置\n- **工作流版本**: " + version + "\n\n" + self.header
                                 + self.task("FIX-5"), encoding="utf-8")
            git("add", "--", ".governance/plan-tracker.md")
            git("commit", "-qm", "project version " + version,
                env={"GIT_AUTHOR_DATE": timestamp, "GIT_COMMITTER_DATE": timestamp})
        self.evd.write_text(self.evidence(2, "FIX-5", "2026-12-04"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            self.assertEqual(self.review()["effective_date"], "2026-12-06")
            self.assertEqual(self.review()["product_code_completed_tasks_out_of_scope"], 1)
            self.assertEqual(self.activation()["effective_date"], "2026-12-06")

            head = self.project / ".git" / "HEAD"
            original = head.read_bytes()
            try:
                for damage in (None, b"interrupted HEAD\n"):
                    with self.subTest(damage=damage):
                        if damage is None:
                            head.unlink()
                        else:
                            head.write_bytes(damage)
                        for read in (self.review, self.activation):
                            result = read()
                            self.assertIsNone(result.get("effective_date"))
                            self.assertIsNone(result["pass"])
                            self.assertTrue(result["scope_date_error"])
            finally:
                head.write_bytes(original)
            for read in (self.review, self.activation):
                self.assertEqual(read()["effective_date"], "2026-12-06")


    def test_unborn_branch_and_damaged_current_ref_produce_distinct_scope(self):
        import subprocess

        def git(*args):
            return subprocess.run(["git", *args], cwd=self.project, env=clean_git_env(),
                                  capture_output=True, check=True).stdout

        git("-c", "init.defaultRefFormat=files", "init", "-q")
        self.plan.write_text(f"## 项目配置\n- **工作流版本**: {FIRST_S26}\n\n" + self.header
                             + self.task("FIX-5"), encoding="utf-8")
        self.evd.write_text(self.evidence(1, "FIX-5", "2026-11-30"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            for read in (self.review, self.activation):
                self.assertEqual(read()["effective_date"], self.start.isoformat())

            git("-c", "user.name=Scope fixture", "-c", "user.email=scope@example.invalid",
                "commit", "-qm", "fixture commit", "--allow-empty")
            target = git("symbolic-ref", "HEAD").decode().strip()
            ref = self.project / git("rev-parse", "--git-path", target).decode().strip()
            ref.write_bytes(ref.read_bytes()[:14] + b"\n")
            for read in (self.review, self.activation):
                with self.subTest(reader=read.__name__):
                    result = read()
                    self.assertIsNone(result.get("effective_date"))
                    self.assertIsNone(result["pass"])
                    self.assertTrue(result["scope_date_error"])

    def test_only_type_identifies_an_audit_in_current_evidence(self):
        self.evd.write_text("| 编号 | 对应任务 ID | 证据类型 | 证据说明 | 事实依据 | 原件位置 | 提交人 | 提交日期 | 关联 Gate | 结论 |\n"
            + self.evidence(1, "FIX-5", "2026-12-01", "八维度审查")
            + self.evidence(2, "FIX-555", "2026-12-01", "开发").replace("说明", "八维度审查功能的实现"),
            encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            self.assertEqual(self.review()["review_gap_tasks"], ["FIX-555"])


    def test_declared_legacy_audit_and_current_writer_share_one_table(self):
        from governance_store import _evidence_cells, _render_evidence_row

        old_header = "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
        old_audit = "| EVD-1 | FIX-5 | 开发 | 八维度审查 | 已核文件 | skills/a | 复核人 | 2026-12-01 | G4 | PASS |\n"
        modern = _render_evidence_row(_evidence_cells(
            evd_id="EVD-2", task_id="FIX-555", evd_type="开发", description="实现了审查功能",
            basis="真实文件核验", artifacts="skills/a", actor="Developer", date_str="2026-12-01",
            gate="G4", conclusion="PASS", refs=[], op_id="op-" + "5" * 32,
        ))
        self.evd.write_text(old_header + old_audit + modern + "\n", encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.review()
        self.assertEqual(result["review_gap_tasks"], ["FIX-555"])
        self.assertEqual(result["unknown_evidence_layout_rows"], 0)
        self.evd.write_text(old_audit, encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.review()
        self.assertEqual(result["unknown_evidence_layout_rows"], 1)
        self.assertEqual(result["review_gap_tasks"], [])

    def test_an_ambiguous_archive_priority_preserves_a_known_role_failure(self):
        archive = self.gov / "archive/tasks"
        archive.mkdir(parents=True)
        header = "| ID | 事项 | 优先级 | 需求 | 目标 | 时间 | 输出 | 判据 | 责任人 | 状态 |\n|---|---|---|---|---|---|---|---|---|---|\n"
        for name, priority in (("a.md", "P0"), ("b.md", "P1")):
            (archive / name).write_text(header + f"| FIX-812 | T | {priority} | — | — | — | — | — | — | 已完成 |\n", encoding="utf-8")
        (archive.parent / "index.md").write_text("## Task 索引\n", encoding="utf-8")
        self.evd.write_text(self.evidence(1, "FIX-5", "2026-12-01")
                            + self.evidence(2, "FIX-5", "2026-12-01", "影响分析"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            result = self.activation()
            self.assertEqual(result["ambiguous_priority_tasks"], ["FIX-812"])
            self.assertFalse(result["pass"])
            self.assertEqual(result["bypassed_tasks"], ["FIX-5"])
            self.evd.write_text(self.evidence(3, "FIX-5", "2026-12-01"), encoding="utf-8")
            result = self.activation()
            self.assertIsNone(result["pass"])
            self.assertFalse(result["applicable"])
            self.plan.write_text(self.header + self.task("FIX-812", "P1"), encoding="utf-8")
            result = self.activation()
            self.assertEqual(result["ambiguous_priority_tasks"], [])
            self.assertTrue(result["pass"])

    def test_git_read_failure_is_not_an_absent_adoption_fact(self):
        import subprocess

        self.plan.write_text(f"## 项目配置\n- **工作流版本**: {FIRST_S26}\n\n## 任务跟踪\n"
                             + self.header + self.task("FIX-5"), encoding="utf-8")
        self.evd.write_text(self.evidence(1, "FIX-5", "2026-12-01"), encoding="utf-8")
        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            self.assertEqual(self.review()["effective_date"], "2026-12-01")
            (self.project / ".git").write_text("this is not a Git worktree link\n", encoding="utf-8")
            for read in (self.review, self.activation):
                result = read()
                self.assertIsNone(result["pass"])
                self.assertIn("无法核实", result["scope_date_error"])
            (self.project / ".git").unlink()
            with patch.object(review_domain, "_scope_git", side_effect=subprocess.TimeoutExpired("git", 15)):
                self.assertIsNone(self.review()["pass"])
                self.assertIn("timed out", self.activation()["scope_date_error"])
            self.assertEqual(self.review()["effective_date"], "2026-12-01")

    def test_bootstrap_history_obeys_remaining_budget_without_poisoning_normal_reads(self):
        import subprocess
        import time
        import bootstrap_aggregate as bootstrap

        real_run = subprocess.run

        def git(command, **kwargs):
            kwargs.setdefault("env", clean_git_env())
            return real_run(command, **kwargs)

        git(["git", "init", "-q"], cwd=self.project, check=True, capture_output=True)
        for version in (BEFORE_S26, FIRST_S26):
            self.plan.write_text("## 项目配置\n- **工作流版本**: " + version + "\n" + self.header,
                                 encoding="utf-8")
            git(["git", "add", "-f", "--", ".governance/plan-tracker.md"], cwd=self.project,
                check=True, capture_output=True)
            git(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", version], cwd=self.project, check=True, capture_output=True)
        committed_date = git(["git", "log", "-1", "--format=%cI"], cwd=self.project,
                             check=True, capture_output=True, text=True).stdout[:10]
        original = self.plan.read_text(encoding="utf-8")
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                now = 10.0
                builder = bootstrap._Builder(deadline=now + 4)
                reads = []

                def read(command, **kwargs):
                    nonlocal now
                    if "log" in command:
                        reads.append("log")
                        self.assertGreater(kwargs["timeout"], 0)
                        self.assertLessEqual(kwargs["timeout"], builder.deadline - now)
                        now = builder.deadline
                        if interrupted:
                            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                    elif "rev-parse" in command:
                        self.assertLessEqual(kwargs["timeout"], builder.deadline - now)
                        now += 1
                    elif "cat-file" in command:
                        reads.append("cat-file")
                    return git(command, **kwargs)

                with patch.object(time, "monotonic", side_effect=lambda: now), patch.object(
                        subprocess, "run", side_effect=read):
                    with self.assertRaises(bootstrap._BudgetExhausted):
                        bootstrap._project_product_scope(self.plan, original, [], builder)
                self.assertEqual(reads, ["log"])
                self.assertEqual(builder.deferred, [{"section": "project.product_code_scope",
                                                     "reason": "budget_exhausted"}])
        adopted, error = review_domain._project_review_effective_date(self.plan)
        self.assertIsNone(error)
        self.assertEqual(adopted.isoformat(), committed_date)

        def cached(command, **kwargs):
            self.assertNotIn("log", command)
            return git(command, **kwargs)

        with patch.object(subprocess, "run", side_effect=cached):
            self.assertEqual(review_domain._project_review_effective_date(
                self.plan, deadline=time.monotonic() + 5), (adopted, None))

    def test_selected_plan_controls_intake_conflicts_and_their_completion_reason(self):
        import change_triage

        self.plan.write_text(self.header + self.task("FIX-961"), encoding="utf-8")
        selected = self.gov / "alternate-plan.md"
        selected_text = self.header + self.task("FIX-963", status="进行中")
        prior = [{"task_id": "FIX-961", "files": ["skills/shared.py"]}]

        def conflict(task_id, text):
            selected.write_text(text, encoding="utf-8")
            result = change_triage.run_triage(
                task_id=task_id, title="Share existing file", priority="P1",
                target_version="未规划版本", depends_on=[], files=["skills/shared.py"],
                demand_source="active-defect", demand_basis="Shared work", acceptance="Verify file",
                plan_tracker_text=text, plan_path=selected, governance_dir=self.gov,
                existing_records=prior)
            self.assertNotIn("error", result)
            item, = result["analysis"]["conflicts"]
            self.assertEqual(item["task_id"], "FIX-961")
            return item

        self.assertNotIn("reason", conflict("FIX-970", selected_text))
        selected_text += self.task("FIX-961", status="进行中")
        self.assertNotIn("reason", conflict("FIX-971", selected_text))

        cold = self.gov / "archive"
        cold.mkdir()
        (cold / "index.md").write_text(
            "## Task 索引\n| Task ID | 状态 | 版本 | 归档文件 |\n|---|---|---|---|\n"
            "| FIX-961 | 已完成 | 1 | tasks/old.md |\n", encoding="utf-8")
        self.assertIn("归档记为完成", conflict("FIX-972", selected_text)["reason"])

    def test_intake_preflight_excludes_nonselected_hot_registry_but_retains_cold_task(self):
        from types import SimpleNamespace
        from change_triage import cmd_change_triage
        from workflow_context_bindings import parse_task_table_rows

        self.plan.write_text(self.header + self.task("ZTEST-951"), encoding="utf-8")
        selected = self.gov / "alternate-plan.md"
        selected.write_text(self.header + self.task("FIX-979", status="进行中"), encoding="utf-8")
        args = SimpleNamespace(task="FIX-979", title="", acceptance="Verify selection",
                               priority="P1", files="skills/x.py", depends_on="ZTEST-951",
                               demand_source="active-defect", demand_basis="Verify scope")
        output = []

        def intake():
            cmd_change_triage(args, host_root=self.project, governance_dir=self.gov, plan_path=selected,
                              read_task_rows=parse_task_table_rows,
                              check_write=workflow_guard_bindings._triage_write_structure_guard,
                              output_json=lambda payload, **kwargs: output.append(payload))

        intake()
        self.assertFalse(output[-1]["task_row_missing"])
        self.assertFalse(output[-1]["analysis"]["dependency"]["unknown_deps"])
        cold = self.gov / "archive"
        cold.mkdir()
        (cold / "index.md").write_text(
            "## Task 索引\n| Task ID | 状态 | 版本 | 归档文件 |\n|---|---|---|---|\n"
            "| ZTEST-951 | 已完成 | 1 | tasks/old.md |\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as rejected:
            intake()
        self.assertEqual(rejected.exception.code, 2)
        self.assertEqual(output[-1]["details"]["cause_key"], "dependency_without_unit")
        self.assertEqual(output[-1]["details"]["dependency"], "ZTEST-951")

    @unittest.skipUnless(sys.platform == "win32", "Git for Windows launches builtins through git.exe")
    def test_windows_bootstrap_budget_controls_the_process_doing_the_git_read(self):
        import os
        import shutil
        import subprocess
        import time

        selected = Path(shutil.which("git.exe")).resolve()
        clean_env = clean_git_env()
        core = Path(subprocess.check_output([selected, "--exec-path"], env=clean_env).decode().strip())
        builtin = core.parent.parent / "bin" / "git.exe"
        if not builtin.is_file() or (selected != builtin and selected.parent.parent != core.parent.parent.parent):
            self.skipTest("PATH selects another Git distribution")

        subprocess.run(["git", "init", "-q"], cwd=self.project, env=clean_git_env(), check=True)
        trace = self.project / "git-trace.jsonl"
        launched = []
        popen = subprocess.Popen

        def observe(*args, **kwargs):
            process = popen(*args, **kwargs)
            launched.append(process.pid)
            return process

        # An unrelated Git helper path must not select the executable.
        env = clean_git_env(extra={"GIT_TRACE2_EVENT": trace.as_posix(),
                                   "GIT_EXEC_PATH": str(self.project)})
        with patch.object(os, "environ", env), patch.object(subprocess, "Popen", side_effect=observe):
            token = review_domain._review_git_deadline.set(time.monotonic() + 10)
            try:
                result = review_domain._scope_git(self.project, ["rev-parse", "--git-dir"])
            finally:
                review_domain._review_git_deadline.reset(token)
        self.assertEqual(result.returncode, 0, result.stderr)
        starts = [e for e in map(json.loads, trace.read_bytes().splitlines())
                  if e.get("event") == "start" and "rev-parse" in e.get("argv", [])]
        native, = starts
        self.assertEqual(launched[-1], int(native["sid"].rsplit("-P", 1)[1], 16))

    @unittest.skipUnless(sys.platform == "win32", "Git for Windows launcher layout")
    def test_unknown_windows_launcher_cannot_read_history_via_an_unrelated_git_exec_path(self):
        import os
        import shutil
        import time

        launcher = self.project / "custom-tools"
        launcher.mkdir()
        shutil.copyfile(shutil.which("git.exe"), launcher / "git.exe")
        trace = self.project / "git-trace.jsonl"
        env = clean_git_env(extra={
            "PATH": str(launcher), "GIT_TRACE2_EVENT": trace.as_posix(),
            "GIT_EXEC_PATH": str(self.project)})
        with patch.object(os, "environ", env):
            token = review_domain._review_git_deadline.set(time.monotonic() + 10)
            try:
                with self.assertRaisesRegex(ValueError, "无法核实"):
                    review_domain._scope_git(self.project, ["log", "-1"])
            finally:
                review_domain._review_git_deadline.reset(token)
        self.assertFalse(trace.exists())

    def test_bounded_partial_clone_reads_only_local_objects(self):
        import os
        import subprocess
        import time

        # Both repositories are disposable. Only the checkout's current blob
        # is materialized; reading its previous revision normally triggers fetch.
        source = self.project / "git-source"
        source.mkdir()

        def git(*args, cwd=source):
            return subprocess.check_output(["git", *args], cwd=cwd, env=clean_git_env(),
                                           stderr=subprocess.PIPE)

        git("init", "-q")
        git("config", "uploadpack.allowFilter", "true")
        for version in ("old", "new"):
            (source / "plan").write_text(version, encoding="utf-8")
            git("add", "plan")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", version)
        oid = git("rev-parse", "HEAD^:plan").decode().strip()
        consumer = self.project / "consumer"
        git("clone", "--no-local", "--filter=blob:none", source.as_uri(), str(consumer))
        objects = consumer / ".git" / "objects"

        def snapshot():
            return {p.relative_to(objects): p.read_bytes() for p in objects.rglob("*") if p.is_file()}

        before = snapshot()
        trace = self.project / "bounded-git.jsonl"
        env = clean_git_env(extra={"GIT_TRACE2_EVENT": trace.as_posix()})
        with patch.object(os, "environ", env):
            token = review_domain._review_git_deadline.set(time.monotonic() + 10)
            try:
                try:
                    result = review_domain._scope_git(consumer, ["cat-file", "-p", oid])
                except ValueError as exc:
                    self.assertIn("按需获取", str(exc))
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
            finally:
                review_domain._review_git_deadline.reset(token)
        self.assertEqual(snapshot(), before)
        for e in map(json.loads, trace.read_bytes().splitlines()):
            if e.get("event") == "child_start":
                self.assertFalse(any(arg == "fetch" or "upload-pack" in arg for arg in e.get("argv", [])), e)

    def test_bounded_legacy_git_checks_its_effective_promisor_configuration(self):
        import os
        import subprocess
        import time

        git = subprocess.run
        git(["git", "init", "-q"], cwd=self.project, env=clean_git_env(), check=True)
        misleading = self.project / "separate-config"
        misleading.write_text("[extensions]\n    partialClone = example\n", encoding="utf-8")

        def legacy(command, **kwargs):
            if "--no-lazy-fetch" in command:
                return subprocess.CompletedProcess(command, 129)
            return git(command, **kwargs)

        # Exercise Git's config reader and boolean parser. Only the option
        # capability is supplied so this regression also runs on recent Git.
        for key, value, enabled in (("remote.store.promisor", "false", False),
                                    ("remote.store.promisor", "yes", True),
                                    ("remote.store.partialclonefilter", "blob:none", True),
                                    ("extensions.partialclone", "store", True)):
            with self.subTest(key=key, value=value):
                git(["git", "config", key, value], cwd=self.project,
                    env=clean_git_env(), check=True)
                env = clean_git_env(extra={
                    "GIT_CONFIG": str(misleading), "GIT_CONFIG_GLOBAL": str(misleading)})
                try:
                    with patch.object(os, "environ", env), patch.object(subprocess, "run", side_effect=legacy):
                        token = review_domain._review_git_deadline.set(time.monotonic() + 10)
                        try:
                            if enabled:
                                with self.assertRaisesRegex(ValueError, "按需获取"):
                                    review_domain._scope_git(self.project, ["rev-parse", "--git-dir"])
                            else:
                                result = review_domain._scope_git(self.project, ["rev-parse", "--git-dir"])
                                self.assertEqual(result.returncode, 0, result.stderr)
                        finally:
                            review_domain._review_git_deadline.reset(token)
                finally:
                    git(["git", "config", "--unset-all", key], cwd=self.project,
                        env=clean_git_env(), check=True)

    def test_bounded_git_distinguishes_no_repository_from_damaged_repository_under_shared_defaults(self):
        import os
        import subprocess
        import time

        self.plan.write_text(f"## 项目配置\n- **工作流版本**: {FIRST_S26}\n" + self.header, encoding="utf-8")
        included = self.project / "remote-defaults"
        included.write_text('[remote "origin"]\n    promisor = true\n', encoding="utf-8")
        global_config = self.project / "shared-config"
        global_config.write_text('[include]\n    path = remote-defaults\n', encoding="utf-8")
        env = clean_git_env(extra={
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CEILING_DIRECTORIES": str(self.project.parent)})
        git = subprocess.run

        def legacy(command, **kwargs):
            if "--no-lazy-fetch" in command:
                return subprocess.CompletedProcess(command, 129)
            return git(command, **kwargs)

        with patch.object(os, "environ", env), patch.object(subprocess, "run", side_effect=legacy), \
                patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            def read():
                return review_domain._project_review_effective_date(self.plan, deadline=time.monotonic() + 10)

            self.assertEqual(read(), (self.start, None))
            (self.project / ".git").write_text("gitdir: missing-worktree-storage\n", encoding="utf-8")
            day, error = read()
            self.assertIsNone(day)
            self.assertIn("无法核实", error)
            self.assertNotIn("按需获取", error)

    def test_bootstrap_counts_distinct_tasks_across_complete_evidence_sources(self):
        import bootstrap_aggregate as bootstrap
        import time

        kwargs = dict(host_root=self.project, envelope={"active_version": "0.1.0", "scenario_hint": "C"},
                      budget_ms=3000, profile="standard",
                      include_session_closure=False)
        cold = self.gov / "archive" / "evidence" / "legacy.md"
        cold.parent.mkdir(parents=True)
        self.evd.write_text(self.evidence(1, "FIX-5", "2026-11-30"), encoding="utf-8")
        cold.write_text(self.evidence(2, "FIX-5", "2026-12-01")
                        + self.evidence(3, "FIX-5", "2026-12-01")
                        + self.evidence(4, "FIX-555", "2026-11-30"), encoding="utf-8")

        def counts():
            payload = bootstrap._build_payload(**kwargs, started=time.monotonic())
            project = payload["project"]
            return (project.get(bootstrap._IN_SCOPE), project.get(bootstrap._OUT_OF_SCOPE)), payload

        with patch.object(review_domain, "S26_RELEASE_UTC_DATE", self.start):
            self.assertEqual(counts()[0], (1, 1))
            cold.write_bytes(b"\xff")
            result, payload = counts()
            self.assertEqual(result, (None, None))
            self.assertTrue(any(str(cold) in note for note in payload["notes"]))
            cold.unlink()
            self.assertEqual(counts()[0], (0, 1))
            self.evd.unlink()
            result, payload = counts()
            self.assertEqual(result, (None, None))
            self.assertTrue(any(self.evd.name in note for note in payload["notes"]))

    def test_bootstrap_does_not_publish_counts_after_evidence_scan_deadline(self):
        import bootstrap_aggregate as bootstrap
        import governance_readers
        import time

        self.evd.write_text(self.evidence(1, "FIX-5", "2026-12-01"), encoding="utf-8")
        cold = self.gov / "archive" / "evidence" / "legacy.md"
        cold.parent.mkdir(parents=True)
        cold.write_text(self.evidence(2, "FIX-555", "2026-11-30")
                        + self.evidence(3, "FIX-5", "2026-12-01"), encoding="utf-8")
        for expires_at in ("EVD-2", "EVD-3"):
            now = 0.0
            parsed = []

            def observe(line):
                nonlocal now
                cells = split_governance_table_row(line)
                if len(cells) > 1 and cells[1].strip().startswith("EVD-"):
                    parsed.append(cells[1].strip())
                    if parsed[-1] == expires_at:
                        now = 1.0
                return cells

            with self.subTest(expires_at=expires_at), patch.object(
                    review_domain, "S26_RELEASE_UTC_DATE", self.start), patch.object(
                    governance_readers, "split_governance_table_row", side_effect=observe), patch.object(
                    time, "monotonic", side_effect=lambda: now):
                envelope = {"active_version": "0.1.0", "scenario_hint": "C"}
                payload = bootstrap._build_payload(self.project, envelope, 1000, "standard", started=0.0,
                                                   include_session_closure=False)
                self.assertIn(expires_at, parsed)
                self.assertEqual(parsed[-1], expires_at)
                self.assertIsNone(payload["project"].get(bootstrap._IN_SCOPE))
                self.assertIsNone(payload["project"].get(bootstrap._OUT_OF_SCOPE))
                self.assertIn({"section": "project.product_code_scope", "reason": "budget_exhausted"},
                              payload["deferred"])
