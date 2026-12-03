"""REL-108 S25 (FIX-589) — the four readers that read active tables by position.

Design input: ``.governance/materials/REL-108/design-0.102.1.md`` S25, red→green
items (1)–(13). The four readers (Check 5 DRI face, Check 9, Check 20, Check 6
via ``parse_task_status_map``) used to read the active table by old column
counts (task id at segment 1, at least 11 or 15 segments) and reported PASS on
the current seven-column template. They now read through the ONE cell entry
point in ``task_priority`` (by header name) and disclose when a column is
absent instead of reporting PASS.

Fixtures are self-contained (the two FIX-559-locked files are not imported).

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s25_seven_column_readers.py -q
"""

import contextlib
import ast
import io
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for _directory in (str(INFRA), str(TESTS)):
    if _directory not in sys.path:
        sys.path.insert(0, _directory)

import archive_parsing  # noqa: E402
from checks import review_domain  # noqa: E402
import gate_consistency  # noqa: E402
import governance_archive_data  # noqa: E402
import health_governance_sections  # noqa: E402
import health_review_sections  # noqa: E402
import host_validation_cli  # noqa: E402
import plan_status  # noqa: E402
import plan_task_selection  # noqa: E402
import task_priority as tp  # noqa: E402
import verify_workflow as vw  # noqa: E402
import workflow_context_bindings as wcb  # noqa: E402

ANCHOR = "op-" + "5" * 32

# ── The current seven-column template (S/core/templates/plan-tracker.md:14) ──

SEVEN_HEADER = "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 验收要求 | 状态 |"
SEVEN_SEP = "| --- | --- | --- | --- | --- | --- | --- |"
# The live repo table names its fourth column 需求来源 instead of 依赖
# (design S25 §1, probe-32) — the by-name lookup for 依赖 reads "no column".
LIVE_HEADER = "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |"


def seven_rows():
    """Six task rows: P0 completed, plain active, bare 已完成, an EVD cell,
    an ``R5-001`` ID (prefix carrying a digit),
    and a row whose dependency cell is exactly one task id."""
    return [
        "| P0 | FIX-9001 | 七列样本一 | — | 9.8.7 | 样本一验收 | ✅ 完成〔{0}〕 |"
        .format(ANCHOR),
        "| P1 | FIX-9002 | 七列样本二 | FIX-9001 | 9.8.7 | 样本二验收 | ⏳ 待执行 |",
        "| P0 | FIX-9003 | 七列样本三 | — | 9.8.7 | 样本三验收 | 已完成 |",
        "| P1 | FIX-9004 | 七列样本四 | — | 9.8.7 | 见 EVD-1234 | ✅ 完成 |",
        "| P2 | R5-001 | 七列样本五 | — | 9.8.7 | 样本五验收 | ✅ 完成〔{0}〕 |"
        .format(ANCHOR),
        "| P1 | FIX-9005 | 七列样本六 | FIX-9002 | 9.8.7 | 样本六验收 | ⏳ 待执行 |",
    ]


def seven_sample(rows=None, header=SEVEN_HEADER):
    return "\n".join([
        "# 计划跟踪", "", "## 当前活跃事项", "", "### 优先级一览", "",
        header, SEVEN_SEP] + list(seven_rows() if rows is None else rows) + [""])


# ── Ten columns, ID in the second cell, plus 负责人 / 计划完成 ──────────────

TEN_HEADER = ("| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 "
              "| 负责人 | 计划完成 | 备注 |")
TEN_SEP = "| " + " | ".join(["---"] * 10) + " |"


def ten_rows():
    return [
        "| P1 | FIX-9101 | 十列样本一 | — | 9.8.7 | 闭环一 | ⏳ 待执行 "
        "| 项目负责人 | 2020-01-01 | 备注一 |",
        "| P1 | FIX-9102 | 十列样本二 | — | 9.8.7 | 闭环二 | ⏳ 待执行 "
        "| 甲+乙 | 2020-01-01 | 备注二 |",
        "| P2 | FIX-9103 | 十列样本三 | — | 9.8.7 | 闭环三 | ⏳ 待执行 "
        "|  | 2099-12-31 | 备注三 |",
    ]


def ten_sample(rows=None):
    return "\n".join([
        "# 计划跟踪", "", "## 样例跟踪表", "", TEN_HEADER, TEN_SEP]
        + list(ten_rows() if rows is None else rows) + [""])


# ── The 0.54-era twenty-column shape (ID first, Owner (DRI)) ────────────────

TWENTY_HEADER = (
    "| ID | 阶段 | 任务项 | 目标/预期结果 | 输入 | 输出 | Owner (DRI) "
    "| 协同角色 | Escalation | 状态 | 优先级 | 计划开始 | 计划完成 "
    "| 实际完成 | Gate | 验收标准 | 证据 | 风险/偏差 | 纠偏动作 | 备注 |")
TWENTY_SEP = "| " + " | ".join(["---"] * 20) + " |"
TWENTY_ROW = (
    "| FIX-9201 | 维护 | 二十列样本 | 目标 | 输入 | 输出 | 项目负责人 "
    "| Claude | 项目负责人 | ⏳ 待执行 | P1 | 2019-12-01 | 2020-01-01 "
    "| — | G8 | 标准 | EVD-999 | — | — | 备注 |")


def twenty_sample(row=TWENTY_ROW):
    return "\n".join([
        "# 计划跟踪", "", "## 样例跟踪表", "", TWENTY_HEADER, TWENTY_SEP,
        row, ""])


def _evidence_row(evd_id, task_id, evd_type="实现", description="test",
                  file_location="skills/test.py", author="Developer",
                  date_str="2026-05-02", gate="G4", notes="PASS"):
    return ("| {0} | {1} | {2} | {3} | {4} | {5} | {6} | {7} | {8} | {9} |"
            .format(evd_id, task_id, evd_type, description, "",
                    file_location, author, date_str, gate, notes))


def _write(root, name, text):
    path = Path(root) / ".governance" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _run_bound(check_name, plan, evidence=""):
    """Run one bound check against a temp plan-tracker / evidence-log."""
    with tempfile.TemporaryDirectory() as td:
        sp = _write(td, "plan-tracker.md", plan)
        ep = _write(td, "evidence-log.md", evidence)
        with patch.object(vw, "SAMPLE_PATH", sp), \
                patch.object(vw, "EVIDENCE_PATH", ep):
            return getattr(vw, check_name)()


def _run_bound_without_evidence(check_name, plan):
    """Run one bound check with no evidence-log file at all (CR0-12)."""
    with tempfile.TemporaryDirectory() as td:
        sp = _write(td, "plan-tracker.md", plan)
        missing = Path(td) / ".governance" / "evidence-log.md"
        with patch.object(vw, "SAMPLE_PATH", sp), \
                patch.object(vw, "EVIDENCE_PATH", missing):
            return getattr(vw, check_name)()


def _capture(fn):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        fn()
    return buffer.getvalue()


class CellEntryReaderTests(unittest.TestCase):
    """(1)(10)(11)(12) — the ONE cell entry point, by header name."""

    def test_seven_column_sample_reads_every_task_row(self):
        """(1) The current template's rows are all read."""
        scan = tp.read_task_rows(seven_sample())
        self.assertEqual([row.task_id for row in scan.rows],
                         ["FIX-9001", "FIX-9002", "FIX-9003", "FIX-9004",
                          "R5-001", "FIX-9005"])
        self.assertEqual(scan.unread_rows, 0)

    def test_cells_are_read_by_header_name(self):
        scan = tp.read_task_rows(seven_sample())
        first = scan.rows[0]
        self.assertEqual(first.cell("优先级"), "P0")
        self.assertEqual(first.cell("状态"), "✅ 完成〔{0}〕".format(ANCHOR))
        self.assertEqual(first.cell("依赖"), "—")
        self.assertIs(first.cell("负责人"), tp.NO_COLUMN)
        self.assertIs(first.cell("计划完成"), tp.NO_COLUMN)

    def test_live_fourth_column_is_not_dependency(self):
        """The repo's live 4th column is 需求来源 — reading 依赖 yields none."""
        scan = tp.read_task_rows(seven_sample(header=LIVE_HEADER))
        self.assertEqual(scan.rows[0].cell("需求来源"), "—")
        self.assertIs(scan.rows[0].cell("依赖"), tp.NO_COLUMN)

    def test_r5_prefixed_id_is_read_from_the_id_column(self):
        """(10) R5-001 is not id-shaped for the in-repo regex; the ID column wins."""
        scan = tp.read_task_rows(seven_sample())
        ids = [row.task_id for row in scan.rows]
        self.assertIn("R5-001", ids)
        self.assertNotIn("EVD-1234", ids)

    def test_evd_cell_is_not_taken_as_task_id(self):
        """(11) A legacy row carrying an EVD-xxx cell still reads by the ID column."""
        scan = tp.read_task_rows(seven_sample())
        row = next(r for r in scan.rows if r.task_id == "FIX-9004")
        self.assertIn("EVD-1234", row.cell("验收要求"))
        self.assertEqual(len([r for r in scan.rows
                              if r.task_id.startswith("EVD-")]), 0)

    def test_dependency_shaped_cell_is_not_taken_as_task_id(self):
        """One row's 依赖 cell is exactly a task id — still not the task id."""
        scan = tp.read_task_rows(seven_sample())
        row = next(r for r in scan.rows if r.task_id == "FIX-9002")
        self.assertEqual(row.cell("依赖"), "FIX-9001")
        self.assertEqual(len(scan.rows), 6)

    def test_requirement_matrix_and_version_plan_yield_no_rows(self):
        """(12) Prose-separated non-task tables never produce task rows."""
        text = "\n".join([
            "# 计划跟踪", "", "## 需求跟踪矩阵", "",
            "需求跟踪回答服务关系。", "",
            "| 需求ID | 需求描述 | 来源 | 优先级 | 关联任务 | 当前状态 | 验证方式 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| REQ-901 | 样本需求 | 用户 | P0 | FIX-9001, FIX-9002 | ✅ 已交付 | 走查 |",
            "", "## 版本规划", "",
            "旧版交付物按标签回查。", "",
            "| 版本 | 状态 | 范围 | 依赖任务 | 计划 |",
            "| --- | --- | --- | --- | --- |",
            "| 9.8.7 | 计划中 | 切片 | FIX-9001 | 见上游 |",
            "",
            "### 优先级一览", "", SEVEN_HEADER, SEVEN_SEP,
            seven_rows()[0], "",
        ])
        scan = tp.read_task_rows(text)
        self.assertEqual([row.task_id for row in scan.rows], ["FIX-9001"])

    def test_headerless_rows_use_content_recognition(self):
        text = "\n".join([
            "# 计划跟踪", "", "### 最近完成（本会话提交窗口）", "",
            "| P1 | FIX-9301 | 样本 | — | 9.8.7 | 交付 | ✅ 完成 |",
            "",
        ])
        scan = tp.read_task_rows(text)
        self.assertEqual(len(scan.rows), 1)
        self.assertEqual(scan.rows[0].task_id, "FIX-9301")
        self.assertEqual(scan.rows[0].cell("优先级"), "P1")

    def test_duplicate_task_id_keeps_the_first_occurrence(self):
        rows = [seven_rows()[0], seven_rows()[0].replace("✅ 完成", "⏳ 待执行")]
        scan = tp.read_task_rows(seven_sample(rows=rows))
        self.assertEqual(len(scan.rows), 1)
        self.assertIn("✅ 完成", scan.rows[0].cell("状态"))

    def test_empty_task_table_reports_its_header(self):
        """(5) An empty table still discloses the header it saw."""
        scan = tp.read_task_rows(seven_sample(rows=[]))
        self.assertEqual(scan.rows, ())
        self.assertTrue(any("优先级" in cells and "ID" in cells
                            for cells in scan.headers))

    def test_ten_and_twenty_column_shapes_read_priority_and_status(self):
        """(3) Ten-column (ID second) and old twenty-column rows read both cells."""
        ten = tp.read_task_rows(ten_sample())
        self.assertEqual(ten.rows[0].task_id, "FIX-9101")
        self.assertEqual(ten.rows[0].cell("优先级"), "P1")
        self.assertEqual(ten.rows[0].cell("状态"), "⏳ 待执行")
        twenty = tp.read_task_rows(twenty_sample())
        self.assertEqual(twenty.rows[0].task_id, "FIX-9201")
        self.assertEqual(twenty.rows[0].cell("优先级"), "P1")
        self.assertEqual(twenty.rows[0].cell("状态"), "⏳ 待执行")

    def test_unresolvable_row_is_counted_not_read(self):
        text = seven_sample(rows=["| P1 |  | 缺号样本 | — | 9.8.7 | — | ⏳ 待执行 |"])
        scan = tp.read_task_rows(text)
        self.assertEqual(scan.rows, ())
        self.assertEqual(scan.unread_rows, 1)

    def test_placeholders_and_annotated_ids_are_unread(self):
        """CR0-09: the ID column must be task-id shaped (R5-001 kept)."""
        scan = tp.read_task_rows(seven_sample(rows=UNREAD_ID_ROWS))
        self.assertEqual([row.task_id for row in scan.rows], ["R5-001"])
        self.assertEqual(scan.unread_rows, 3)

    def test_priority_cell_is_returned_without_paired_markers(self):
        """CR0-04: the priority cell is normalized; other cells stay raw."""
        text = seven_sample(rows=[
            "| **P0** | FIX-9901 | 加粗样本 | — | 9.8.7 | 验收 | ✅ 完成〔{0}〕 |"
            .format(ANCHOR),
            "| `P1` | FIX-9902 | 反引号样本 | — | 9.8.7 | 验收 | **⏳ 待执行** |",
        ])
        scan = tp.read_task_rows(text)
        self.assertEqual(scan.rows[0].cell("优先级"), "P0")
        self.assertEqual(scan.rows[1].cell("优先级"), "P1")
        self.assertEqual(scan.rows[1].cell("状态"), "**⏳ 待执行**")

    def test_owner_column_alias_owner_dri(self):
        """CR0-07: the 0.54.1 header names its owner column Owner (DRI)."""
        scan = tp.read_task_rows(twenty_sample())
        row = scan.rows[0]
        self.assertTrue(row.has("负责人"))
        self.assertEqual(row.cell("负责人"), "项目负责人")

    def test_multi_table_document_keys_each_row_by_its_own_header(self):
        """CR0-02 / CR1-03: table A, B, A again, then a reordered header."""
        scan = tp.read_task_rows(MULTI_TABLE_DOC)
        self.assertEqual([row.task_id for row in scan.rows],
                         ["FIX-9801", "FIX-9201", "FIX-9803", "FIX-9805"])
        third = scan.rows[2]
        self.assertEqual(third.cell("优先级"), "P2")
        self.assertEqual(third.cell("状态"), "⏳ 待执行")
        fourth = scan.rows[3]
        self.assertEqual(fourth.cell("优先级"), "P3")
        self.assertEqual(fourth.cell("状态"), "⏳ 待执行")

    def test_tables_directly_under_headings_yield_no_task_rows(self):
        """CR0-13: the template's matrix/version table need no prose line."""
        scan = tp.read_task_rows(NO_PROSE_TABLES)
        self.assertEqual([row.task_id for row in scan.rows], ["FIX-9001"])

    def test_headed_matrix_with_status_cell_does_not_become_a_headerless_task_table(self):
        text = MATRIX_WITH_STATUS_ROW + "\n" + seven_sample(rows=seven_rows()[:1])
        scan = tp.read_task_rows(text)
        self.assertEqual([row.task_id for row in scan.rows], ["FIX-9001"])
        self.assertEqual(scan.unread_rows, 0)
        self.assertEqual([task.task_id for task in tp.parse_task_dependencies(text)], ["FIX-9001"])
        self.assertEqual(list(tp.task_row_layout(text)), [scan.rows[0].line_index])


class CompletionPredicateTests(unittest.TestCase):
    """(2)(13) — the ONE row completion predicate."""

    def test_verified_completed_cells(self):
        self.assertTrue(tp.task_row_is_completed("✅ 完成〔{0}〕".format(ANCHOR)))
        self.assertTrue(tp.task_row_is_completed("✅ 完成"))
        self.assertTrue(tp.task_row_is_completed("已完成"))
        self.assertTrue(tp.task_row_is_completed(" 已完成 "))

    def test_unanchored_handwritten_committed_is_not_complete(self):
        """(13) S23 rule ②/⑤ keeps a bare committed cell in flight (FIX-393)."""
        self.assertFalse(tp.task_row_is_completed("committed"))
        self.assertFalse(tp.task_row_is_completed("已提交 (2026-09-26)"))
        self.assertTrue(tp.task_row_is_completed(
            "✅ committed〔{0}〕".format(ANCHOR)))

    def test_terminated_and_withdrawn_are_not_complete(self):
        self.assertFalse(tp.task_row_is_completed("已终止"))
        self.assertFalse(tp.task_row_is_completed("已撤回（历史版本未复证）"))
        self.assertFalse(tp.task_row_is_completed("完成（待审查）"))


class Check20ActivationTests(unittest.TestCase):
    """(2)(5)(6) — Check 20 reads the active table through the entry point."""

    _CUTOFF = review_domain.S26_RELEASE_UTC_DATE
    _PRODUCT_EVIDENCE_DAY = _CUTOFF.isoformat() if _CUTOFF else "2026-05-02"
    _EVIDENCE = "\n".join([
        _evidence_row("EVD-9001", "FIX-9001", evd_type="影响分析",
                      description="Analyst: 跨层影响分析",
                      file_location="skills/a.py", author="Analyst"),
        _evidence_row("EVD-9002", "FIX-9001", evd_type="实现",
                      description="实现", file_location="commands/b.md",
                      date_str=_PRODUCT_EVIDENCE_DAY),
    ])

    def test_p0_anchored_completed_task_is_counted(self):
        """(2) A P0 task whose cell is 「✅ 完成〔op-…〕」 enters the set."""
        result = _run_bound("check_agent_activation", seven_sample(),
                            self._EVIDENCE)
        self.assertEqual(result["total_p0_cross_layer"], 1)
        self.assertEqual(result["analyst_activated"], 1)
        self.assertEqual(result["task_rows_read"], 6)

    def test_empty_table_is_not_applicable_and_names_the_header(self):
        """(5) No rows read → 不适用 + the header seen, never PASS."""
        result = _run_bound("check_agent_activation",
                            seven_sample(rows=[]), self._EVIDENCE)
        self.assertFalse(result["applicable"])
        self.assertIn("优先级", result["reason"])
        self.assertIn("ID", result["reason"])
        self.assertNotIn("[PASS]", result["reason"])

    def test_rows_read_without_p0_report_the_count(self):
        """(6) Rows read and no P0 → PASS that names the row count."""
        rows = [row for row in seven_rows() if "| P0 |" not in row]
        result = _run_bound("check_agent_activation",
                            seven_sample(rows=rows), self._EVIDENCE)
        self.assertTrue(result["applicable"])
        self.assertTrue(result["pass"])
        self.assertIn("4 task rows read", result["reason"])

    def test_bold_priority_p0_row_is_counted(self):
        """CR0-04: a **P0** cell counts like a bare P0 cell."""
        rows = ["| **P0** | FIX-9001 | 加粗样本 | — | 9.8.7 | 验收 | ✅ 完成〔{0}〕 |"
                .format(ANCHOR)]
        result = _run_bound("check_agent_activation",
                            seven_sample(rows=rows), self._EVIDENCE)
        self.assertEqual(result["total_p0_cross_layer"], 1)
        self.assertEqual(result["analyst_activated"], 1)

    def test_old_twenty_column_row_is_counted(self):
        """CR0-08: the 0.54-era twenty-column shape (P0, 已完成) is counted."""
        row = TWENTY_ROW.replace("| ⏳ 待执行 | P1 |", "| 已完成 | P0 |")
        evidence = "\n".join([
            _evidence_row("EVD-9011", "FIX-9201", evd_type="影响分析",
                          description="Analyst: 跨层影响分析",
                          file_location="skills/a.py", author="Analyst"),
            _evidence_row("EVD-9012", "FIX-9201", evd_type="实现",
                          description="实现", file_location="commands/b.md",
                          date_str=self._PRODUCT_EVIDENCE_DAY),
        ])
        result = _run_bound("check_agent_activation", twenty_sample(row),
                            evidence)
        self.assertTrue(result["applicable"])
        self.assertEqual(result["total_p0_cross_layer"], 1)
        self.assertEqual(result["task_rows_read"], 1)

    def test_mixed_rows_skip_without_crashing(self):
        """CR0-03: a row without 优先级 is skipped, not an AttributeError."""
        text = "\n".join([
            "# 计划跟踪", "", "## 活跃事项", "", SEVEN_HEADER, SEVEN_SEP,
            seven_rows()[0], "",
            "### 最近完成（本会话提交窗口）", "",
            "| FIX-9010 | 窗口样本 | — | 9.8.7 | 交付 | ✅ 完成 |", "",
        ])
        result = _run_bound("check_agent_activation", text, self._EVIDENCE)
        self.assertEqual(result["total_p0_cross_layer"], 1)
        self.assertIn("跳过 1 行", result["reason"])
        self.assertNotIn("skipped", result["reason"])

    def test_activation_reports_unread_and_skipped_together(self):
        text = seven_sample([seven_rows()[0], seven_rows()[1].replace("FIX-9002", "待定")])
        text += "\n### 最近完成（本会话提交窗口）\n\n| FIX-9010 | 窗口 | — | 9.8.7 | 交付 | ✅ 完成 |\n"
        result = _run_bound("check_agent_activation", text, self._EVIDENCE)
        self.assertIn("未读 1 行，跳过 1 行", result["reason"])

    def test_activation_both_fail_faces_show_skipped_coverage(self):
        text = seven_sample([seven_rows()[0], seven_rows()[1].replace("FIX-9002", "待定")])
        result = _run_bound("check_agent_activation", text, self._EVIDENCE.replace("Analyst", "Developer"))
        self.assertEqual(result["bypassed_tasks"], ["FIX-9001"])
        for printed in (self._run_cli_check20(result),
                        _capture(lambda: health_review_sections.section_20_agent_activation(lambda: result))):
            with self.subTest(output=printed):
                self.assertIn("[FAIL] 1 task(s) with impact analysis but no Analyst:", printed)
                self.assertIn("未读 1 行", printed)
                self.assertLess(printed.index("- FIX-9001"), printed.index(result["reason"]))

    def test_empty_table_print_face_is_info(self):
        """CR0-01: the empty-table face prints [INFO], never [PASS]."""
        result = _run_bound("check_agent_activation",
                            seven_sample(rows=[]), self._EVIDENCE)
        printed = _capture(lambda: health_review_sections
                           .section_20_agent_activation(lambda: result))
        self.assertIn("[INFO]", printed)
        self.assertIn("优先级", printed)
        self.assertNotIn("[PASS]", printed)

    def test_evidence_log_missing_is_not_applicable(self):
        """CR0-12 / Q14: no evidence-log → 不适用, no counts, no PASS."""
        result = _run_bound_without_evidence("check_agent_activation",
                                             seven_sample())
        self.assertFalse(result["applicable"])
        self.assertIn("证据日志不存在", result["reason"])
        printed = _capture(lambda: health_review_sections
                           .section_20_agent_activation(lambda: result))
        self.assertIn("[INFO]", printed)
        self.assertNotIn("[PASS]", printed)
        # R2 Q14: the two count lines are unverified numbers — not printed.
        self.assertNotIn("P0 cross-layer product tasks:", printed)
        self.assertNotIn("Analyst activated:", printed)

    def test_pass_face_prints_the_two_count_lines(self):
        """R2 Q14: an applicable face still prints both counts."""
        result = _run_bound("check_agent_activation", seven_sample(),
                            self._EVIDENCE)
        printed = _capture(lambda: health_review_sections
                           .section_20_agent_activation(lambda: result))
        self.assertIn("P0 cross-layer product tasks: 1", printed)
        self.assertIn("Analyst activated: 1", printed)
        self.assertIn("[PASS]", printed)

    def _run_cli_check20(self, result):
        """Run host_validation_cli's Check 19+20 block with a ready result."""
        args = types.SimpleNamespace(fail_on_issues=False)
        team = {"total_tasks": 0, "reviewed": 0, "unreviewed": 0,
                "review_gap_tasks": []}
        return _capture(lambda: host_validation_cli.cmd_check_agent_team(
            args,
            check_agent_activation=lambda: result,
            check_agent_team_review=lambda: team))

    def test_cli_check20_not_applicable_prints_info_without_counts(self):
        """CR1-07(a) / Q14: the CLI face renders INFO and drops the counts."""
        result = _run_bound("check_agent_activation",
                            seven_sample(rows=[]), self._EVIDENCE)
        printed = self._run_cli_check20(result)
        self.assertIn("[INFO] {0}".format(result["reason"]), printed)
        self.assertNotIn("[PASS] {0}".format(result["reason"]), printed)
        self.assertNotIn("P0 cross-layer product tasks:", printed)
        self.assertNotIn("Analyst activated:", printed)

    def test_cli_check20_pass_prints_reason_and_counts(self):
        """CR1-07(a): the applicable CLI face prints the data reason."""
        result = _run_bound("check_agent_activation", seven_sample(),
                            self._EVIDENCE)
        printed = self._run_cli_check20(result)
        self.assertIn("P0 cross-layer product tasks: 1", printed)
        self.assertIn("Analyst activated: 1", printed)
        self.assertTrue(result["reason"])
        self.assertIn("[PASS] {0}".format(result["reason"]), printed)

    def test_cli_check20_bypassed_lists_tasks(self):
        """CR1-07(a): the FAIL branch lists the bypassed task ids."""
        result = dict(_run_bound("check_agent_activation", seven_sample(),
                                 self._EVIDENCE))
        result["analyst_bypassed"] = 1
        result["bypassed_tasks"] = ["FIX-9001"]
        printed = self._run_cli_check20(result)
        self.assertIn("[FAIL] 1 task(s) with impact analysis but no Analyst",
                      printed)
        self.assertIn("FIX-9001", printed)

    def test_pass_face_renders_the_data_reason(self):
        """CR0-01: the pass line renders the data face's reason."""
        result = _run_bound("check_agent_activation", seven_sample(),
                            self._EVIDENCE)
        printed = _capture(lambda: health_review_sections
                           .section_20_agent_activation(lambda: result))
        self.assertIn("[PASS]", printed)
        self.assertTrue(result["reason"])
        self.assertIn(result["reason"], printed)

    def test_blind_read_guard(self):
        """(7) The rows read equal the sample table's task rows."""
        result = _run_bound("check_agent_activation", seven_sample())
        self.assertEqual(result["task_rows_read"], len(seven_rows()))


class Check5And9DisclosureTests(unittest.TestCase):
    """(4)(5) — Check 5's DRI face and Check 9 disclose a missing column."""

    def test_current_template_dri_face_is_not_applicable(self):
        result = _run_bound("check_protocol_compliance", seven_sample())
        self.assertFalse(result["dri_applicable"])
        self.assertIn("负责人", result["dri_reason"])
        self.assertIn("不适用", result["dri_reason"])
        self.assertEqual(result["dri_violations"], [])
        self.assertEqual(result["task_rows_read"], 6)

    def test_current_template_dri_output_is_not_pass(self):
        result = _run_bound("check_protocol_compliance", seven_sample())
        printed = _capture(lambda: health_governance_sections
                           .section_5_protocol_compliance(lambda: result))
        self.assertNotIn("All active tasks have unique DRI", printed)
        self.assertIn("不适用", printed)
        self.assertIn("负责人", printed)

    def test_current_template_check9_is_not_applicable(self):
        result = _run_bound("check_task_deadline", seven_sample())
        self.assertFalse(result["applicable"])
        self.assertIn("计划完成", result["reason"])
        self.assertIn("不适用", result["reason"])
        self.assertEqual(result["overdue"], [])
        # CR0-12: not applicable → Total is 0; the row count lives in the reason.
        self.assertEqual(result["total_active"], 0)
        self.assertIn("6", result["reason"])

    def test_current_template_check9_output_is_not_pass(self):
        result = _run_bound("check_task_deadline", seven_sample())
        printed = _capture(lambda: health_governance_sections
                           .section_9_task_deadlines(lambda: result))
        self.assertNotIn("No active tasks with passed plan-complete dates",
                         printed)
        self.assertIn("不适用", printed)
        self.assertIn("计划完成", printed)
        self.assertIn("Total active tasks checked: 0", printed)

    def test_check9_missing_status_column_names_status(self):
        """CR0-12: 计划完成 present but 状态 absent → name 状态, not 'empty'."""
        header = ("| 优先级 | ID | 事项 | 依赖 | 目标版本 | 验收要求 | 计划完成 |")
        text = "\n".join([
            "# 计划跟踪", "", "## 活跃事项", "", header,
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| P1 | FIX-9151 | 无状态列 | — | 9.8.7 | 验收 | 2020-01-01 |", "",
        ])
        result = _run_bound("check_task_deadline", text)
        self.assertFalse(result["applicable"])
        self.assertIn("状态", result["reason"])
        self.assertNotIn("所有活跃行", result["reason"])
        self.assertEqual(result["total_active"], 0)

    def test_check9_empty_plan_values_is_its_own_reason(self):
        header = ("| 优先级 | ID | 事项 | 依赖 | 目标版本 | 验收要求 | 状态 | 计划完成 |")
        text = "\n".join([
            "# 计划跟踪", "", "## 活跃事项", "", header,
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            "| P1 | FIX-9161 | 空期限 | — | 9.8.7 | 验收 | ⏳ 待执行 |  |", "",
        ])
        result = _run_bound("check_task_deadline", text)
        self.assertFalse(result["applicable"])
        self.assertIn("none", result["reason"])

    def test_old_shape_with_both_columns_is_still_checked(self):
        """(4) A table carrying 负责人 + 计划完成 keeps the old checks."""
        dri = _run_bound("check_protocol_compliance", ten_sample())
        self.assertTrue(dri["dri_applicable"])
        flagged = {v["task_id"]: v["violations"]
                   for v in dri["dri_violations"]}
        self.assertIn("FIX-9102", flagged)
        self.assertIn("FIX-9103", flagged)
        self.assertTrue(any("multi-valued" in item
                            for item in flagged["FIX-9102"]))
        self.assertTrue(any("empty" in item for item in flagged["FIX-9103"]))
        deadlines = _run_bound("check_task_deadline", ten_sample())
        self.assertTrue(deadlines["applicable"])
        self.assertEqual({t["task_id"] for t in deadlines["overdue"]},
                         {"FIX-9101", "FIX-9102"})
        self.assertEqual(deadlines["total_active"], 3)

    def test_owner_dri_alias_face_is_applicable_and_flags_rows(self):
        """CR0-07: the twenty-column shape's owner face keeps checking."""
        dri = _run_bound("check_protocol_compliance", twenty_sample())
        self.assertTrue(dri["dri_applicable"])
        self.assertEqual(dri["dri_violations"], [])
        text = twenty_sample().replace("| 项目负责人 |", "|  |", 1)
        flagged = _run_bound("check_protocol_compliance", text)
        self.assertTrue(flagged["dri_applicable"])
        self.assertEqual([v["task_id"] for v in flagged["dri_violations"]],
                         ["FIX-9201"])

    def test_applicable_dri_face_discloses_unread_rows(self):
        """CR0-09: the unread count reaches the applicable face's reason."""
        text = ten_sample(rows=ten_rows() + [
            "| P1 | 待定 | 未读样本 | — | 9.8.7 | 闭环 | ⏳ 待执行 "
            "| 负责人甲 | 2020-01-01 | 备注 |"])
        dri = _run_bound("check_protocol_compliance", text)
        self.assertTrue(dri["dri_applicable"])
        self.assertIn("未读 1 行", dri["dri_reason"])

    def test_applicable_dri_print_face_renders_the_data_reason(self):
        """CR1-07(b): the applicable face prints dri_reason, not a fixed line."""
        result = _run_bound("check_protocol_compliance", TEN_TIER_PLAN)
        self.assertTrue(result["dri_applicable"])
        self.assertEqual(result["dri_violations"], [])
        printed = _capture(lambda: health_governance_sections
                           .section_5_protocol_compliance(lambda: result))
        self.assertIn("[PASS]", printed)
        self.assertIn(result["dri_reason"], printed)
        self.assertIn("未读 1 行", printed)

    def test_check9_applicable_reason_names_unread_rows(self):
        """CR1-02: the applicable reason carries the unread sentence."""
        result = _run_bound("check_task_deadline", TEN_TIER_PLAN)
        self.assertTrue(result["applicable"])
        self.assertIn("未读 1 行", result["reason"])

    def test_deadline_warn_prints_coverage(self):
        result = _run_bound("check_task_deadline", NO_STATUS_SECOND_TABLE)
        printed = _capture(lambda: health_governance_sections.section_9_task_deadlines(lambda: result))
        self.assertIn("[WARN] 1 active task(s) with plan-complete date passed (", printed)
        self.assertIn("另有 1 行没有状态格、未检查", printed)
        self.assertIn("Total active tasks checked: 1", printed)

    def test_deadline_pass_prints_coverage(self):
        result = _run_bound("check_task_deadline", TEN_TIER_PLAN.replace("2020-01-01", "2099-12-31"))
        printed = _capture(lambda: health_governance_sections.section_9_task_deadlines(lambda: result))
        self.assertIn("[PASS] No active tasks with passed plan-complete dates (", printed)
        self.assertIn("未读 1 行", printed)

    def test_deadline_print_without_reason_keeps_legacy_messages(self):
        result = _run_bound("check_task_deadline", NO_STATUS_SECOND_TABLE)
        del result["reason"]
        printed = _capture(lambda: health_governance_sections.section_9_task_deadlines(lambda: result))
        self.assertIn("[WARN] 1 active task(s) with plan-complete date passed:", printed)
        result["overdue"] = []
        printed = _capture(lambda: health_governance_sections.section_9_task_deadlines(lambda: result))
        self.assertIn("[PASS] No active tasks with passed plan-complete dates.", printed)

    def test_mixed_tables_count_only_rows_with_deadline_field(self):
        text = ten_sample(rows=[ten_rows()[0]]) + "\n" + seven_sample(rows=[seven_rows()[1]])
        result = _run_bound("check_task_deadline", text)
        self.assertEqual(result["total_active"], 1)
        self.assertIn("另有 1 行没有计划完成格、未检查", result["reason"])

    def test_mixed_tables_disclose_missing_owner_field(self):
        text = ten_sample(rows=[ten_rows()[0]]) + "\n" + seven_sample(rows=[seven_rows()[1]])
        result = _run_bound("check_protocol_compliance", text)
        self.assertTrue(result["dri_applicable"])
        self.assertIn("另有 1 行没有负责人格、未检查", result["dri_reason"])

    def test_dri_warn_prints_unread_coverage_after_violations(self):
        text = ten_sample(rows=[ten_rows()[1], ten_rows()[0].replace("FIX-9101", "待定")])
        result = _run_bound("check_protocol_compliance", text)
        printed = _capture(lambda: health_governance_sections.section_5_protocol_compliance(lambda: result))
        self.assertIn("[WARN] 1 active task(s) with DRI violations:", printed)
        self.assertIn("未读 1 行", printed)
        self.assertLess(printed.index("- FIX-9102"), printed.index(result["dri_reason"]))

    def test_check9_counts_rows_without_a_status_cell(self):
        """Q10: a task row with no 状态 cell is counted and disclosed."""
        result = _run_bound("check_task_deadline", NO_STATUS_SECOND_TABLE)
        self.assertTrue(result["applicable"])
        self.assertIn("另有 1 行没有状态格、未检查", result["reason"])
        self.assertEqual(result["total_active"], 1)
        self.assertEqual([t["task_id"] for t in result["overdue"]],
                         ["FIX-9151"])

    def test_all_four_readers_name_the_unread_row(self):
        """Q4: the ten-column sample plus one 待定 row — all four readers."""
        dri = _run_bound("check_protocol_compliance", TEN_TIER_PLAN)
        self.assertTrue(dri["dri_applicable"])
        self.assertIn("未读 1 行", dri["dri_reason"])
        deadlines = _run_bound("check_task_deadline", TEN_TIER_PLAN)
        self.assertTrue(deadlines["applicable"])
        self.assertIn("未读 1 行", deadlines["reason"])
        activation = _run_bound("check_agent_activation", TEN_TIER_PLAN)
        self.assertTrue(activation["applicable"])
        self.assertIn("未读 1 行", activation["reason"])
        tiers = _run_bound("check_tier_audit_completeness", TEN_TIER_PLAN)
        self.assertTrue(tiers["applicable"])
        self.assertIn("未读 1 行", tiers["reason"])

    def test_check9_reads_the_twenty_column_shape(self):
        """(3) The old twenty-column row's 计划完成 is read by name."""
        twenty = twenty_sample()
        dri = _run_bound("check_protocol_compliance", twenty)
        self.assertTrue(dri["dri_applicable"])
        deadlines = _run_bound("check_task_deadline", twenty)
        self.assertTrue(deadlines["applicable"])
        self.assertEqual([t["task_id"] for t in deadlines["overdue"]],
                         ["FIX-9201"])

    def test_blind_read_guard(self):
        """(7) Both readers read every sample task row."""
        self.assertEqual(
            _run_bound("check_protocol_compliance", seven_sample())
            ["task_rows_read"], len(seven_rows()))
        self.assertEqual(
            _run_bound("check_task_deadline", seven_sample())
            ["task_rows_read"], len(seven_rows()))


TIER_PLAN = "\n".join([
    "# 计划跟踪", "", "## 实施路线图（DEC-052）", "",
    "Tier 0-A: 样本层", "",
    "  AUDIT-9401 (P0) — 样本审计一",
    "  AUDIT-9402 (P1) — 样本审计二", "",
    "## 当前活跃事项", "", "### 优先级一览", "",
    SEVEN_HEADER, SEVEN_SEP,
    "| P0 | AUDIT-9401 | 样本一 | — | 9.8.7 | 验收一 | {0} |".format(
        "✅ 完成〔{0}〕".format(ANCHOR)),
    "| P1 | AUDIT-9402 | 样本二 | — | 9.8.7 | 验收二 | {0} |".format(
        "✅ 完成〔{0}〕".format(ANCHOR)),
    "",
])


def tier_plan(first_status, second_status="✅ 完成〔{0}〕".format(ANCHOR)):
    return TIER_PLAN.replace("✅ 完成〔{0}〕".format(ANCHOR), first_status, 1) \
        .replace("✅ 完成〔{0}〕".format(ANCHOR), second_status, 1)


# The 0.54-era twenty-column shape carrying the same two tier tasks (CR0-08:
# the "old shape still reports" case must use the OLD table, not the 7-col one).
TWENTY_TIER_PLAN = "\n".join([
    "# 计划跟踪", "", "## 实施路线图（DEC-052）", "",
    "Tier 0-A: 样本层", "",
    "  AUDIT-9401 (P0) — 样本审计一",
    "  AUDIT-9402 (P1) — 样本审计二", "",
    "## 样例跟踪表", "", TWENTY_HEADER, TWENTY_SEP,
    "| AUDIT-9401 | 维护 | 样本一 | 目标 | 输入 | 输出 | 项目负责人 "
    "| Claude | 项目负责人 | 已完成 | P0 | 2019-12-01 | 2020-01-01 "
    "| — | G8 | 标准 | EVD-999 | — | — | 备注 |",
    "| AUDIT-9402 | 维护 | 样本二 | 目标 | 输入 | 输出 | 项目负责人 "
    "| Claude | 项目负责人 | 已完成 | P1 | 2019-12-01 | 2020-01-01 "
    "| — | G8 | 标准 | EVD-999 | — | — | 备注 |",
    "",
])


def twenty_tier_plan(first_status, second_status="已完成"):
    return TWENTY_TIER_PLAN.replace("已完成", first_status, 1).replace(
        "已完成", second_status, 1)


# Q4: the ten-column shape carrying the Tier tasks plus one 待定 row — every
# one of the four readers must name the unread row in its reason.
TEN_TIER_PLAN = "\n".join([
    "# 计划跟踪", "", "## 实施路线图（DEC-052）", "",
    "Tier 0-A: 样本层", "",
    "  AUDIT-9401 (P0) — 样本审计一",
    "  AUDIT-9402 (P1) — 样本审计二", "",
    "## 样例跟踪表", "", TEN_HEADER, TEN_SEP,
    "| P0 | AUDIT-9401 | 样本一 | — | 9.8.7 | 闭环一 | ✅ 完成〔{0}〕 "
    "| 项目负责人 | 2020-01-01 | 备注一 |".format(ANCHOR),
    "| P1 | AUDIT-9402 | 样本二 | — | 9.8.7 | 闭环二 | ⏳ 待执行 "
    "| 项目负责人 | 2020-01-01 | 备注二 |",
    "| P1 | 待定 | 未读样本 | — | 9.8.7 | 闭环 | ⏳ 待执行 "
    "| 项目负责人 | 2020-01-01 | 备注三 |",
    "",
])

# Q10: the first table declares 状态; the second recognized table does not.
# One row carries a task id and a 计划完成 cell but no 状态 cell — counted and
# disclosed, never silently skipped.
NO_STATUS_SECOND_TABLE = "\n".join([
    "# 计划跟踪", "",
    "## 活跃事项", "",
    "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 验收要求 | 状态 | 计划完成 |",
    "| --- | --- | --- | --- | --- | --- | --- | --- |",
    "| P1 | FIX-9151 | 有状态样本 | — | 9.8.7 | 验收 | ⏳ 待执行 | 2020-01-01 |",
    "", "## 摘要", "",
    "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 验收要求 | 计划完成 |",
    "| --- | --- | --- | --- | --- | --- | --- |",
    "| P1 | FIX-9152 | 无状态样本 | — | 9.8.7 | 验收 | 2020-01-01 |",
    "",
])


# Four tables in one document: seven-column, twenty-column, seven-column
# AGAIN, then a seven-column table with a DIFFERENT column order. Table A, B,
# A (CR1-03): the round-0 reader's ``headers[-1]`` picked table B's header for
# the third table and misread its rows; the fourth table pins the reordered
# header. Each row must be keyed by its OWN table's header (CR0-02: the dedup
# list is disclosure only).
REVERSED_SEVEN_HEADER = "| ID | 优先级 | 事项 | 依赖 | 目标版本 | 验收要求 | 状态 |"
MULTI_TABLE_DOC = "\n".join([
    "# 计划跟踪", "",
    "## 活跃事项", "", "### 优先级一览", "",
    SEVEN_HEADER, SEVEN_SEP,
    "| P0 | FIX-9801 | 七列甲 | — | 9.8.7 | 验收甲 | ✅ 完成〔{0}〕 |".format(
        ANCHOR),
    "", "## 样例跟踪表", "",
    TWENTY_HEADER, TWENTY_SEP, TWENTY_ROW,
    "", "## 完成事项", "",
    SEVEN_HEADER, SEVEN_SEP,
    "| P2 | FIX-9803 | 七列乙 | — | 9.8.7 | 验收乙 | ⏳ 待执行 |",
    "", "## 换列序", "",
    REVERSED_SEVEN_HEADER, SEVEN_SEP,
    "| FIX-9805 | P3 | 反序丙 | — | 9.8.7 | 验收丙 | ⏳ 待执行 |",
    "",
])

# The template's own matrix (5 columns, no status column) and version-plan
# table sit DIRECTLY under their headings — no prose line in between
# (CR0-13: the recognition's marker requirement keeps them out).
NO_PROSE_TABLES = "\n".join([
    "# 计划跟踪", "",
    "## 需求跟踪矩阵",
    "| 需求 ID | 来源 | 用户目标 | 验收入口 | 对应任务 |",
    "| --- | --- | --- | --- | --- |",
    "| REQ-901 | 用户 | 目标 | 入口 | FIX-9001 |",
    "| REQ-902 | 用户 | 目标 | 入口 | FIX-9002 |", "",
    "## 版本规划",
    "| 版本 | 状态 | 范围 |",
    "| --- | --- | --- |",
    "| 9.8.7 | 计划中 | 切片 FIX-9001 |", "",
    "### 优先级一览", "", SEVEN_HEADER, SEVEN_SEP, seven_rows()[0], "",
])

# Gap H (R2 Q13): a headed matrix with a task-shaped ID and status marker
# exercises the boundary with FIX-251's headerless task window.
MATRIX_WITH_STATUS_ROW = "\n".join([
    "# 计划跟踪", "",
    "## 需求跟踪矩阵",
    "| 需求ID | 需求描述 | 来源 | 优先级 | 关联任务 | 状态 | 验证方式 |",
    "| --- | --- | --- | --- | --- | --- | --- |",
    "| REQ-901 | 样本需求 | 用户 | P0 | FIX-9001 | ⏳ 待执行 | 走查 |",
    "",
])

# ID-column placeholders and an annotated whole string are unread (CR0-09);
# R5-001 stays readable.
UNREAD_ID_ROWS = [
    "| P1 | 待定 | 占位甲 | — | 9.8.7 | 验收 | ⏳ 待执行 |",
    "| P1 | — | 占位乙 | — | 9.8.7 | 验收 | ⏳ 待执行 |",
    "| P1 | FIX-589（步一） | 注记丙 | — | 9.8.7 | 验收 | ⏳ 待执行 |",
    "| P2 | R5-001 | 样本丁 | — | 9.8.7 | 验收 | ✅ 完成〔{0}〕 |".format(
        ANCHOR),
]


class Check6CompletionPredicateTests(unittest.TestCase):
    """(8) — Check 6 judges completion with the ONE row predicate."""

    def test_anchored_completed_tier_is_reported(self):
        result = _run_bound("check_tier_audit_completeness", TIER_PLAN)
        self.assertEqual([d["tier_id"] for d in
                          result["completed_without_audit"]], ["0-A"])
        self.assertEqual(result["task_rows_read"], 2)

    def test_unread_count_and_status_map_share_one_row_scan(self):
        plan = TIER_PLAN + "\n" + "| P1 | — | 样本 | — | 9.8.7 | 验收 | ⏳ 待执行 |\n"
        with patch.object(tp, "read_task_rows", wraps=tp.read_task_rows) as read_rows:
            result = _run_bound("check_tier_audit_completeness", plan)
        self.assertEqual(result["task_rows_read"], 2)
        self.assertIn("未读 1 行", result["reason"])
        read_rows.assert_called_once()

    def test_public_zero_argument_status_override_still_controls_tier_completion(self):
        def read_status():
            return {"AUDIT-9401": "已完成", "AUDIT-9402": "已完成"}

        plan = tier_plan("⏳ 待执行", "⏳ 待执行")
        with patch.object(vw, "parse_task_status_map", read_status):
            result = _run_bound("check_tier_audit_completeness", plan)
        self.assertEqual([detail["tier_id"] for detail in result["completed_without_audit"]], ["0-A"])
        self.assertEqual(result["all_details"][0]["task_statuses"], read_status())

    def test_terminated_tier_is_not_reported(self):
        result = _run_bound("check_tier_audit_completeness",
                            tier_plan("已终止", "已终止"))
        self.assertEqual(result["completed_without_audit"], [])
        self.assertEqual([d["tier_id"] for d in result["incomplete_tiers"]],
                         ["0-A"])

    def test_withdrawn_tier_is_not_reported(self):
        result = _run_bound("check_tier_audit_completeness",
                            tier_plan("已撤回（历史版本未复证）",
                                      "已撤回（历史版本未复证）"))
        self.assertEqual(result["completed_without_audit"], [])

    def test_bare_completed_word_still_reports_old_shape(self):
        """CR0-08: the regression pin uses the OLD twenty-column table."""
        result = _run_bound("check_tier_audit_completeness",
                            twenty_tier_plan("已完成", "已完成"))
        self.assertEqual([d["tier_id"] for d in
                          result["completed_without_audit"]], ["0-A"])

    def test_unanchored_committed_tier_is_not_reported(self):
        result = _run_bound("check_tier_audit_completeness",
                            tier_plan("committed", "committed"))
        self.assertEqual(result["completed_without_audit"], [])

    def test_empty_status_map_is_not_applicable(self):
        plan = "\n".join([
            "# 计划跟踪", "", "## 实施路线图（DEC-052）", "",
            "Tier 0-B: 样本层", "", "  AUDIT-9501 (P0) — 样本审计", "",
        ])
        result = _run_bound("check_tier_audit_completeness", plan)
        self.assertFalse(result["applicable"])
        self.assertIn("任务行", result["reason"])

    def test_no_tier_definitions_is_not_applicable(self):
        """CR0-06: no Tier definitions → data face is 不适用, not clean-pass."""
        result = _run_bound("check_tier_audit_completeness", seven_sample())
        self.assertFalse(result["applicable"])
        self.assertIn("没有 Tier 定义", result["reason"])
        self.assertEqual(result["all_details"], [])

    def test_no_tier_definitions_print_face_is_info(self):
        """CR0-01: the print face renders the data reason, not a PASS."""
        result = _run_bound("check_tier_audit_completeness", seven_sample())
        printed = _capture(lambda: health_governance_sections
                           .section_6_tier_audits(lambda: result))
        self.assertIn("[INFO]", printed)
        self.assertIn("不适用：没有 Tier 定义", printed)
        self.assertNotIn("[PASS]", printed)

    def test_print_face_reports_a_completed_tier_without_audit(self):
        """CR1-07(c): the completed-without-audit face is a WARN, not a PASS."""
        result = _run_bound("check_tier_audit_completeness", TIER_PLAN)
        printed = _capture(lambda: health_governance_sections
                           .section_6_tier_audits(lambda: result))
        self.assertIn("[WARN]", printed)
        self.assertIn("0-A", printed)
        self.assertNotIn("[PASS]", printed)

    def test_print_face_passes_with_the_audit_evidence_id(self):
        """CR1-07(c): a completed Tier WITH audit gets the PASS line."""
        evidence = _evidence_row("EVD-9401", "TIER-0-A-AUDIT")
        result = _run_bound("check_tier_audit_completeness", TIER_PLAN,
                            evidence)
        self.assertEqual([d["tier_id"] for d in result["completed_with_audit"]],
                         ["0-A"])
        printed = _capture(lambda: health_governance_sections
                           .section_6_tier_audits(lambda: result))
        self.assertIn("[PASS] Tier 0-A: 2/2 tasks completed, "
                      "audit TIER-0-A-AUDIT found.", printed)

    def test_incomplete_tier_lists_only_pending_tasks(self):
        """CR0-05: the pending list comes from the data face, not a literal."""
        plan = tier_plan("⏳ 待执行", "✅ 完成〔{0}〕".format(ANCHOR))
        result = _run_bound("check_tier_audit_completeness", plan)
        detail = result["incomplete_tiers"][0]
        self.assertEqual(list(detail.get("pending_tasks", {})), ["AUDIT-9401"])
        printed = _capture(lambda: health_governance_sections
                           .section_6_tier_audits(lambda: result))
        self.assertIn("AUDIT-9401", printed)
        self.assertNotIn("AUDIT-9402", printed)

    def test_blind_read_guard(self):
        result = _run_bound("check_tier_audit_completeness", TIER_PLAN)
        self.assertEqual(result["task_rows_read"], 2)

    def test_applicable_tier_prints_data_reason(self):
        result = _run_bound("check_tier_audit_completeness", TEN_TIER_PLAN)
        self.assertTrue(result["applicable"])
        self.assertIn("未读 1 行", result["reason"])
        printed = _capture(lambda: health_governance_sections.section_6_tier_audits(lambda: result))
        self.assertIn(result["reason"], printed)

    def test_unread_rows_are_named_in_the_reason(self):
        plan = TIER_PLAN.replace(
            SEVEN_SEP + "\n",
            SEVEN_SEP + "\n| P1 | 待定 | 未读样本 | — | 9.8.7 | 验收 | ⏳ 待执行 |\n",
            1)
        result = _run_bound("check_tier_audit_completeness", plan)
        self.assertIn("未读 1 行", result["reason"])


class SameVerdictGuardTests(unittest.TestCase):
    """(7) — the entry point agrees with the three readers already right today."""

    def _row_shapes(self):
        return [
            ("| P1 | FIX-9601 | 样本 | — | 9.8.7 | 验收 | ⏳ 待执行 |",
             SEVEN_HEADER),
            ("| **P0** | FIX-9604 | 加粗样本 | — | 9.8.7 | 验收 | ⏳ 待执行 |",
             SEVEN_HEADER),
            ("| P1 | FIX-9602 | 样本 | — | 9.8.7 | 闭环 | ⏳ 待执行 | 负责人 | 2020-01-01 | 备注 |",
             TEN_HEADER),
            ("| **P2** | FIX-9605 | 加粗样本 | — | 9.8.7 | 闭环 | ⏳ 待执行 | 负责人 | 2020-01-01 | 备注 |",
             TEN_HEADER),
            ("| FIX-9603 | 维护 | 样本 | 目标 | 输入 | 输出 | 负责人 "
             "| Claude | 负责人 | ⏳ 待执行 | P1 | 2019-12-01 | 2020-01-01 "
             "| — | G8 | 标准 | EVD-1 | — | — | 备注 |", TWENTY_HEADER),
            ("| FIX-9606 | 维护 | 样本 | 目标 | 输入 | 输出 | 负责人 "
             "| Claude | 负责人 | ⏳ 待执行 | **P1** | 2019-12-01 | 2020-01-01 "
             "| — | G8 | 标准 | EVD-1 | — | — | 备注 |", TWENTY_HEADER),
        ]

    def _parse(self, row, header):
        text = "\n".join(["# 计划跟踪", "", "## 样例跟踪表", "",
                          header, "| " + " | ".join(["---"] * len(
                              [c for c in header.split("|")[1:-1]])) + " |",
                          row, ""])
        return text, tp.parse_task_dependencies(text)[0]

    def test_priority_and_status_agree_with_the_three_existing_readers(self):
        mismatches = []
        for row, header in self._row_shapes():
            text, dep = self._parse(row, header)
            entry = tp.read_task_rows(text).rows[0]
            if dep.task_id != entry.task_id:
                mismatches.append((header[:12], "id", dep.task_id,
                                   entry.task_id))
            if dep.priority != entry.cell("优先级"):
                mismatches.append((header[:12], "priority", dep.priority,
                                   entry.cell("优先级")))
            if dep.status != entry.cell("状态"):
                mismatches.append((header[:12], "status", dep.status,
                                   entry.cell("状态")))
            if dep.priority != plan_task_selection\
                    ._task_priority_from_table_parts(row.split("|")):
                mismatches.append((header[:12], "plan_task_selection",
                                   dep.priority, row.split("|")[1]))
            status_col = archive_parsing._find_status_column(header)
            if archive_parsing._parse_task_status(row, status_col) != \
                    _archive_strip(entry.cell("状态")):
                mismatches.append((header[:12], "archive_parsing",
                                   archive_parsing._parse_task_status(
                                       row, status_col),
                                   entry.cell("状态")))
        self.assertEqual(mismatches, [])

    def test_p3_pin_entry_vs_single_source(self):
        """The seven-column reader preserves the declaration; normalization supports P3."""
        for declared, expected in (("P3", "P3"), ("P4", "P9")):
            with self.subTest(declared=declared):
                text = seven_sample(rows=[
                    f"| {declared} | FIX-9951 | 优先级样本 | — | 9.8.7 | 验收 | ⏳ 待执行 |"])
                cell = tp.read_task_rows(text).rows[0].cell("优先级")
                self.assertEqual(cell, declared)
                self.assertEqual(tp._parse_priority(cell), expected)

    # The divergent set of the S23 frozen list: the design §4 classes (the
    # named cells) plus the frozen cells that fall into the same classes
    # (the decoration-led compound cell and the leading-word + narrative ✅).
    NAMED_DIVERGENT = {
        "已终止",                                   # class: trailing terminal
        "✅ 已完成但测试未完成",                      # class: veto word outranks ✅
        "完成（待审查）",                            # class: bare 完成 + bracket
        "⏳ 部分已完成",                             # class: active marker + 已完成
        "⏳ ✅ committed",                           # class: decoration strip
        "🔄 M-0 ✅ (2026-09-19)——双半面产出 + R0 定向复审通过；批 1 启动",
        "审查中（✅ 代码完成）",
    }

    def _divergent_cells(self, cells):
        divergent = set()
        for cell in cells:
            triple = (tp.task_row_is_completed(cell),
                      plan_status._status_is_completed_cell(cell),
                      wcb._status_is_terminal_cell(cell))
            if not (triple[0] == triple[1] == triple[2]):
                divergent.add(cell)
        return divergent

    def _frozen_cells(self):
        import test_rel108_s23_row_state as s23
        additions = ["已终止", "✅ 已完成但测试未完成", "完成（待审查）",
                     "⏳ ✅ committed", "⏳ 部分已完成"]
        constructed = [cell for cell, _state in s23._constructed()]
        for cell in additions:
            self.assertIn(cell, constructed)
        return (list(s23.REPO_FORMS) + list(s23.CONSUMER_FORMS)
                + constructed)

    def test_divergent_set_is_exactly_the_named_cells(self):
        """CR0-10: divergence is compared cell by cell, not by pattern."""
        self.assertEqual(self._divergent_cells(self._frozen_cells()),
                         self.NAMED_DIVERGENT)

    def test_guard_is_red_for_an_unnamed_divergence(self):
        """CR0-10: a same-pattern but unnamed cell still reds the guard."""
        extra = "审查中（✅ 交付完成）"
        self.assertNotIn(extra, self.NAMED_DIVERGENT)
        self.assertNotEqual(
            self._divergent_cells(self._frozen_cells() + [extra]),
            self.NAMED_DIVERGENT)

    def test_named_difference_classes(self):
        """The four named classes have the exact values from design §4."""
        self.assertEqual(
            (tp.task_row_is_completed("已终止"),
             plan_status._status_is_completed_cell("已终止"),
             wcb._status_is_terminal_cell("已终止")),
            (False, True, True))
        self.assertEqual(
            (tp.task_row_is_completed("✅ 已完成但测试未完成"),
             plan_status._status_is_completed_cell("✅ 已完成但测试未完成"),
             wcb._status_is_terminal_cell("✅ 已完成但测试未完成")),
            (True, False, False))
        self.assertEqual(
            (tp.task_row_is_completed("完成（待审查）"),
             plan_status._status_is_completed_cell("完成（待审查）"),
             wcb._status_is_terminal_cell("完成（待审查）")),
            (False, True, True))
        self.assertEqual(
            (tp.task_row_is_completed("⏳ ✅ committed"),
             plan_status._status_is_completed_cell("⏳ ✅ committed"),
             wcb._status_is_terminal_cell("⏳ ✅ committed")),
            (False, False, True))

    def test_new_design_rows_have_the_measured_triples(self):
        """Q12: the two new design-table rows plus 「⏳ 部分已完成」, measured.

        The values are the measured triples of the three predicates
        (``task_row_is_completed`` / ``plan_status._status_is_completed_cell``
        / ``wcb._status_is_terminal_cell``), in that order — the design
        table's {实测} placeholders.
        """
        measured = {
            "审查中（✅ 代码完成）": (False, True, True),
            "🔄 M-0 ✅ (2026-09-19)——双半面产出 + R0 定向复审通过；批 1 启动":
                (False, False, True),
            "⏳ 部分已完成": (False, True, True),
        }
        mismatches = []
        for cell, expected in measured.items():
            triple = (tp.task_row_is_completed(cell),
                      plan_status._status_is_completed_cell(cell),
                      wcb._status_is_terminal_cell(cell))
            if triple != expected:
                mismatches.append((cell[:20], expected, triple))
        self.assertEqual(mismatches, [])


def _archive_strip(cell):
    """The archive reader's own leading/trailing decoration strip."""
    import unicodedata

    status = cell
    while status:
        if unicodedata.category(status[0]) in (
                "So", "Sk", "Sc", "Sm", "Zs", "Cf"):
            status = status[1:].strip()
        else:
            break
    while status:
        if unicodedata.category(status[-1]) in (
                "So", "Sk", "Sc", "Sm", "Zs", "Cf"):
            status = status[:-1].strip()
        else:
            break
    return status


class HotTableCompletionRegressionTests(unittest.TestCase):
    """Hot-table completion uses the declared task identity."""

    def test_hot_table_completed_set(self):
        """The hot face reads a declared ID with a digit in its prefix."""
        with tempfile.TemporaryDirectory() as td:
            _write(td, "plan-tracker.md", seven_sample())
            source = governance_archive_data.GovernanceDataSource(
                Path(td) / ".governance")
            self.assertEqual(
                source.get_all_completed_task_ids(),
                frozenset({"FIX-9001", "FIX-9003", "FIX-9004", "R5-001"}))

    def test_declared_digit_prefix_controls_status_and_never_borrows_the_dependency_id(self):
        plan = seven_sample(rows=[
            "| P1 | R5-001 | 已交付 | FIX-9701 | 9.8.7 | 验收 | 已完成 |",
            "| P1 | R5-002 | 未交付 | FIX-9702 | 9.8.7 | 验收 | ⏳ 待执行 |",
            "| P1 | R5-003（注记） | 待核对 | FIX-9703 | 9.8.7 | 验收 | 已完成 |",
        ])
        self.assertEqual([row.task_id for row in tp.read_task_rows(plan).rows], ["R5-001", "R5-002"])
        with tempfile.TemporaryDirectory() as td:
            _write(td, "plan-tracker.md", plan)
            source = governance_archive_data.GovernanceDataSource(Path(td) / ".governance")
            self.assertEqual(source.get_all_completed_task_ids(), frozenset({"R5-001"}))

    def test_terminated_hot_row_stays_in_flight(self):
        with tempfile.TemporaryDirectory() as td:
            _write(td, "plan-tracker.md", seven_sample(rows=[
                "| P1 | FIX-9701 | 样本 | — | 9.8.7 | 验收 | 已终止 |",
                "| P1 | FIX-9702 | 样本 | — | 9.8.7 | 验收 | ✅ 已完成但测试未完成 |",
            ]))
            source = governance_archive_data.GovernanceDataSource(
                Path(td) / ".governance")
            self.assertEqual(source.get_all_completed_task_ids(),
                             frozenset({"FIX-9702"}))

    def test_archive_row_with_checkmark_counts_as_completed(self):
        """CR1-01: the archive face judges through the ONE predicate.

        An archived row whose status cell is 「✅ 已交付」 — NOT the exact
        word 「已完成」 — is completed under the predicate (the pre-S25
        archive face compared the cell literally). The hot table is empty so
        only the archive branch can contribute.
        """
        with tempfile.TemporaryDirectory() as td:
            gov = Path(td) / ".governance"
            (gov / "archive" / "tasks").mkdir(parents=True)
            (gov / "archive" / "index.md").write_text(
                "# index\n", encoding="utf-8")
            _write(td, "plan-tracker.md", seven_sample(rows=[]))
            (gov / "archive" / "tasks" / "v0.md").write_text("\n".join([
                "# v0.1.0 — 旧版本",
                "| FIX-8001 | 维护 | 归档一 | 目标 | 输入 | 输出 | 负责人 "
                "| Claude | 负责人 | ✅ 已交付 | P1 | 2019-12-01 | 2020-01-01 "
                "| — | G8 | 标准 | EVD-1 | — | — | 备注 |",
                "| FIX-8002 | 维护 | 归档二 | 目标 | 输入 | 输出 | 负责人 "
                "| Claude | 负责人 | 已终止 | P1 | 2019-12-01 | 2020-01-01 "
                "| — | G8 | 标准 | EVD-2 | — | — | 备注 |",
                "",
            ]), encoding="utf-8")
            source = governance_archive_data.GovernanceDataSource(gov)
            self.assertEqual(source.get_all_completed_task_ids(),
                             frozenset({"FIX-8001"}))


_COMPLETED_LITERAL = "已完成"
# The closed allowlist of 「已完成」 comparison sites: (path relative to INFRA,
# enclosing function) -> the number of comparison expressions carrying the
# literal in that function. The count is part of the key (R2 Q7): adding one
# more comparison to an allowlisted function changes it and reds the guard.
_ALLOWED_DEFINITIONS = {
    # The two completion-predicate families' definitions.
    ("task_priority.py", "task_row_is_completed"): 1,     # S25 predicate
    ("plan_status.py", "_status_is_completed_cell"): 1,   # FIX-479 family
    # Three sites that are NOT task-row completion verdicts (R2 Q3: no lock
    # extension): an archived index status-label mapping, an overview header
    # text scan, and Check 28c's delivered check.
    ("checks/risk_domain.py", "_archive_terminal_task_statuses"): 1,
    ("gate_judgment.py", "_check_completed_ratio"): 1,
    ("hot_governance_facts.py", "_status_cell_is_delivered"): 1,
}


def _carries_completed_literal(node):
    """True when a comparison operand carries the 「已完成」 string literal.

    The walk descends into containers: ``status in ("已完成", "已交付")``
    carries the literal inside a Tuple operand (CR1-05: the container form
    must red too).
    """
    return any(
        isinstance(child, ast.Constant) and isinstance(child.value, str)
        and _COMPLETED_LITERAL in child.value
        for child in ast.walk(node))


def _comparison_owners(tree):
    """Map ``id(Compare)`` to the innermost enclosing def name.

    Both ``def`` and ``async def`` open a scope (R2 Q7: an async function must
    be attributed to itself). A comparison outside every function stays
    unowned — the caller treats that as a problem, never as a pass.
    """
    owners = {}
    stack = []

    class _Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Compare(self, node):
            if stack:
                owners[id(node)] = stack[-1]
            self.generic_visit(node)

    _Visitor().visit(tree)
    return owners


def _completed_site_counts(root):
    """``({(relative path, function): count}, [problems])`` for ``root``.

    CR1-04 / Q7: a real directory scan, so a temp tree can prove that a NEW
    file (or a NEW comparison in an allowlisted function) reds the guard. The
    path key is the posix path RELATIVE TO ``root`` (relative to INFRA for the
    repository scan), never a bare file name. A file that cannot be parsed is
    returned in ``problems`` — the guard treats it as red, not as an empty
    (green) result.
    """
    root = Path(root)
    sites = {}
    problems = []
    for path in sorted(root.rglob("*.py")):
        if "tests" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            problems.append("{0}: {1}".format(relative, type(exc).__name__))
            continue
        owners = _comparison_owners(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            operands = [node.left] + list(node.comparators)
            if not any(_carries_completed_literal(op) for op in operands):
                continue
            owner = owners.get(id(node))
            if owner is None:
                problems.append(
                    "{0}: module-level comparison carrying {1}".format(
                        relative, _COMPLETED_LITERAL))
                continue
            key = (relative, owner)
            sites[key] = sites.get(key, 0) + 1
    return sites, problems


def _guard_offenders(root):
    """Sites whose (path, function, count) is not allowlisted, plus problems."""
    sites, problems = _completed_site_counts(root)
    offenders = {
        "{0}::{1}".format(path, function): count
        for (path, function), count in sites.items()
        if _ALLOWED_DEFINITIONS.get((path, function)) != count
    }
    return offenders, problems


def _guard_passes(root):
    offenders, problems = _guard_offenders(root)
    return not offenders and not problems


class HandwrittenRowPredicateGuardTests(unittest.TestCase):
    """Acceptance / CR1-04 / CR1-05 / R2 Q7: no second handwritten predicate."""

    def test_completed_literal_comparisons_only_at_the_definitions(self):
        sites, problems = _completed_site_counts(INFRA)
        self.assertEqual(problems, [])
        self.assertEqual(sites, _ALLOWED_DEFINITIONS)

    def test_a_new_file_with_the_literal_reds(self):
        """CR1-04: a real file in a real directory scan reds the guard."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "other_module.py").write_text(
                'def is_done(status):\n'
                '    return "已完成" == status\n', encoding="utf-8")
            offenders, problems = _guard_offenders(td)
        self.assertEqual(problems, [])
        self.assertEqual(offenders, {"other_module.py::is_done": 1})

    def test_container_operand_form_is_discovered(self):
        """R2 Q7: ``status in ("已完成", ...)`` is a comparison finding."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "container_form.py").write_text(
                'def check(status):\n'
                '    return status in ("已完成", "已交付")\n',
                encoding="utf-8")
            sites, problems = _completed_site_counts(td)
        self.assertEqual(problems, [])
        self.assertEqual(sites, {("container_form.py", "check"): 1})

    def test_same_filename_and_function_keep_distinct_relative_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for folder in ("a", "b"):
                (root / folder).mkdir()
                (root / folder / "x.py").write_text(
                    'def check(status):\n    return status == "已完成"\n', encoding="utf-8")
            sites, problems = _completed_site_counts(root)
        self.assertEqual(problems, [])
        self.assertEqual(sites, {("a/x.py", "check"): 1, ("b/x.py", "check"): 1})

    def test_second_comparison_in_the_same_function_reds(self):
        """R2 Q7: the allow key carries the count — one more comparison reds."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "task_priority.py").write_text(
                'def task_row_is_completed(cell):\n'
                '    if cell == "已完成":\n'
                '        return True\n'
                '    return cell != "已完成"\n', encoding="utf-8")
            sites, problems = _completed_site_counts(td)
            passes = _guard_passes(td)
        self.assertEqual(problems, [])
        self.assertEqual(
            sites, {("task_priority.py", "task_row_is_completed"): 2})
        self.assertFalse(passes)

    def test_guard_sees_reversed_negated_and_stripped_forms(self):
        """R2 Q7: either operand side, ``!=`` and ``.strip()`` all count."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "reversed_form.py").write_text(
                'def check(status):\n    return "已完成" == status\n',
                encoding="utf-8")
            (Path(td) / "negated_form.py").write_text(
                'def check(status):\n    return status != "已完成"\n',
                encoding="utf-8")
            (Path(td) / "stripped_form.py").write_text(
                'def check(value):\n'
                '    return value.strip() == "已完成"\n', encoding="utf-8")
            (Path(td) / "narrative_form.py").write_text(
                'def note():\n    return "已完成"\n', encoding="utf-8")
            sites, problems = _completed_site_counts(td)
        self.assertEqual(problems, [])
        self.assertEqual(sites, {
            ("reversed_form.py", "check"): 1,
            ("negated_form.py", "check"): 1,
            ("stripped_form.py", "check"): 1,
        })

    def test_async_def_owns_its_comparison(self):
        """R2 Q7: ``async def`` is a scope — a new async site reds."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "async_form.py").write_text(
                'async def check(status):\n'
                '    if status.strip() == "已完成":\n'
                '        return True\n'
                '    return False\n', encoding="utf-8")
            sites, problems = _completed_site_counts(td)
            passes = _guard_passes(td)
        self.assertEqual(problems, [])
        self.assertEqual(sites, {("async_form.py", "check"): 1})
        self.assertFalse(passes)

    def test_unparsable_file_is_red_not_empty(self):
        """R2 Q7: a parse failure is a problem, never a silent empty result."""
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "broken_module.py").write_text(
                'def broken(:\n    return "已完成" == value\n',
                encoding="utf-8")
            offenders, problems = _guard_offenders(td)
            passes = _guard_passes(td)
        self.assertNotEqual(problems, [])
        self.assertIn("broken_module.py", problems[0])
        self.assertFalse(passes)

    def test_no_two_clause_row_predicate_outside_the_definition(self):
        """``x.is_completed() or … == "已完成"`` must not reappear (AD-2)."""
        pattern = re.compile(r"\w+\.is_completed\(\)\s*or\b")
        offenders = []
        for path in sorted(INFRA.rglob("*.py")):
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                offenders.append("{0}:{1}".format(path.name, line))
        self.assertEqual(offenders, [])


class ReaderFourStatusMapTests(unittest.TestCase):
    """Check 6's map reader — ``parse_task_status_map`` by header name."""

    def test_status_map_reads_the_current_template(self):
        text = seven_sample().replace(
            "## 当前活跃事项", "\n".join([
                "## 需求跟踪矩阵", "",
                "需求跟踪回答服务关系。", "",
                "| 需求ID | 需求描述 | 来源 | 优先级 | 关联任务 | 当前状态 | 验证方式 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
                "| REQ-901 | 样本需求 | 用户 | P0 | FIX-9001 | ✅ 已交付 | 走查 |",
                "", "## 当前活跃事项"]), 1)
        with tempfile.TemporaryDirectory() as td:
            sp = _write(td, "plan-tracker.md", text)
            with patch.object(vw, "SAMPLE_PATH", sp):
                status_map = vw.parse_task_status_map()
        self.assertEqual(status_map["FIX-9001"],
                         "✅ 完成〔{0}〕".format(ANCHOR))
        self.assertEqual(status_map["FIX-9002"], "⏳ 待执行")
        self.assertEqual(len(status_map), len(seven_rows()))
        self.assertNotIn("REQ-901", status_map)


if __name__ == "__main__":
    unittest.main()
