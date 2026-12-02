"""S19 decision-table contracts at the structural check and archive boundaries."""
import contextlib
from datetime import date
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import archive
import governance_store
from checks.version import extract_skill_version
from governance_readers import markdown_table_cells
from ledger_identifiers import check_structural_validity
from health_governance_sections import section_14_structural_validity
from plugin_assets import structural_issue_is_blocking
from release_check_bindings import blocking_structural_issues


HEADER = ("编号", "日期", "主题", "背景", "决策内容", "备选方案", "选择原因", "影响范围",
          "决策人", "关联任务", "后续动作")
LONG = ("DEC-21", "2026-11-30", "", "", "Keep this decision", "", "Reason", "",
        "Reviewer", "", "")
COMPACT = ("DEC-22", "2026-11-30", "Reviewer", "Keep this decision", "")


def row(cells):
    return "| " + " | ".join(cells) + " |\n"


def header(cells=HEADER):
    return row(cells) + row(["---"] * len(cells))


class DecisionFieldTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.log = self.gov / "decision-log.md"
        for name in ("plan-tracker.md", "evidence-log.md"):
            (self.gov / name).write_text("# Fixture\n", encoding="utf-8")

    def findings(self, body):
        self.log.write_text(body, encoding="utf-8")
        before = self.log.read_bytes()
        issues = check_structural_validity(
            governance_dir=self.gov, skill_file=lambda: INFRA.parent / "SKILL.md",
            manifest_file=lambda: INFRA.parent / "core" / "manifest.json",
            extract_skill_version=extract_skill_version,
            split_markdown_table_row=markdown_table_cells)
        self.assertEqual(before, self.log.read_bytes())
        return [i for i in issues if i.get("file") == ".governance/decision-log.md"]

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                               str(INFRA / "verify_workflow.py"), "--project-root",
                               str(self.root), *args], cwd=self.root, text=True,
                              encoding="utf-8", capture_output=True, check=False,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def test_long_missing_reason_with_named_and_fallback_columns(self):
        order = [2, 8, 1, 0, 4, 3, 5, 7, 6, 9, 10]
        cells = list(LONG)
        cells[6] = ""
        for prefix, data, number, fallback in [
            (header(), cells, 3, False),
            (header([HEADER[i] for i in order]), [cells[i] for i in order], 3, False),
            ("", cells, 1, True),
        ]:
            with self.subTest(prefix=prefix):
                issues = self.findings(prefix + row(data))
                errors = [i for i in issues if structural_issue_is_blocking(i)]
                self.assertEqual(len(errors), 1, issues)
                self.assertEqual(errors[0]["line"], number)
                self.assertIn("选择原因", errors[0]["detail"])
                if fallback:
                    self.assertIn("无表头，按模板列序", errors[0]["detail"])

    def test_all_required_and_optional_fields(self):
        for position in (0, 1, 4, 6, 8):
            cells = list(LONG)
            cells[position] = ""
            with self.subTest(position=position):
                issues = self.findings(header() + row(cells))
                self.assertTrue(any(HEADER[position] in i["detail"] and
                                    structural_issue_is_blocking(i) for i in issues), issues)
        self.assertFalse(self.findings(header() + row(LONG)))
        for position, value, label in [(1, "", "日期"), (1, "not-ISO", "日期"),
                                       (1, "2026-02-30", "日期"), (2, "", "决策人"),
                                       (3, "", "决策内容"), (0, "", "编号")]:
            cells = list(COMPACT)
            cells[position] = value
            with self.subTest(compact=cells):
                issues = self.findings(header() + row(cells))
                self.assertTrue(any(label in i["detail"] and structural_issue_is_blocking(i)
                                    for i in issues), issues)
        self.assertFalse(self.findings(row(COMPACT)))
        without_id = self.findings(row(("", *COMPACT[1:])))
        self.assertTrue(any("编号" in i["detail"] and structural_issue_is_blocking(i)
                            for i in without_id))

    def test_information_by_file_and_nonblocking_cli(self):
        body = header() + row(LONG) + row(COMPACT) + row(COMPACT[:4]) + row(COMPACT[:3])
        issues = self.findings(body)
        self.assertEqual(len(issues), 2, issues)
        self.assertTrue(all(i.get("severity") == "INFO" for i in issues))
        shapes = next(i["detail"] for i in issues if "未识别的行形" in i["detail"])
        for note in ("第 5 行 4 格", "第 6 行 3 格"):
            self.assertIn(note, shapes)
        self.assertTrue(any("关联任务" in i["detail"] for i in issues))
        cli = self.cli("check-structural-validity")
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertIn("[INFO]", cli.stdout)
        self.assertNotIn("[FAIL]", cli.stdout)
        self.assertNotIn("[WARN]", cli.stdout)

    def test_headerless_compaction_and_historical_sections(self):
        issues = self.findings(row(LONG) + row(COMPACT))
        self.assertEqual(len(issues), 1, issues)
        self.assertIn("无表头，按模板列序", issues[0]["detail"])
        legacy = self.findings("## DEC-30: old\n日期: today\n")
        self.assertTrue(any(i["type"] == "decision_missing_fields" for i in legacy))
        body = "## Example\n" + header(("Key", "Value")) + row(("a", "b"))
        self.assertFalse(self.findings(body))
        single_long = self.findings(row(LONG))
        self.assertEqual([i["severity"] for i in single_long], ["INFO"])
        self.assertIn("无表头，按模板列序", single_long[0]["detail"])
        self.assertFalse(self.findings("~~~md\n" + row(COMPACT[:4]) + "~~~\n"))
        self.assertFalse(self.findings(row(("DEC-30", "2026-11-30", "Owner", "\x60a|b\x60", ""))))

    def test_native_writer_and_operator_command(self):
        self.log.write_text("# Decisions\n", encoding="utf-8")
        result = self.cli("decision-append", "--decider", "Owner", "--content", "Decision",
                          "--date", "2026-11-30", "--basis", "Reason")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("decision-append op-", text)
        self.assertFalse(self.findings(text))
        check = self.cli("check-structural-validity")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.findings(row(("DEC-31", "", "Owner", "Decision", "")))
        check = self.cli("check-structural-validity")
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        self.assertIn("日期", check.stdout)

    def test_reader_observes_actual_writer_columns(self):
        # A distinct experimental width makes a copied production literal observable.
        with patch.object(governance_store, "DEC_COLUMNS", 6), \
                patch.object(governance_store, "DEC_MANDATORY_CELLS", 3):
            optional_content = ("DEC-42", "2026-11-30", "Owner", "", "", "new")
            self.assertFalse(self.findings(row(optional_content)))
            unknown = self.findings(row(COMPACT))
            self.assertTrue(any("未识别的行形" in i["detail"] for i in unknown))

    def test_aggregate_and_release_classify_layout_without_hiding_errors(self):
        mixed = self.findings(header() + row(COMPACT))
        self.assertFalse(blocking_structural_issues(mixed))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            total = section_14_structural_validity(lambda: mixed, blocking_structural_issues)
        self.assertEqual(total, 0)
        self.assertIn("[INFO]", output.getvalue())
        self.assertNotIn("[WARN]", output.getvalue())
        errors = self.findings(header() + row((COMPACT[0], "", *COMPACT[2:])))
        self.assertEqual(len(blocking_structural_issues(errors)), 1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(section_14_structural_validity(lambda: errors,
                                                          blocking_structural_issues), 1)

    def test_archive_uses_supplied_writer_width_and_content_position(self):
        # The Q6 date window admits this real temporary row. Vary both writer
        # constants and inspect the archived heading and the preserved row.
        decision = row(("DEC-41", "2026-09-01", "actor", "", "later", "basis"))
        self.log.write_text("# Decisions\n" + header() + decision, encoding="utf-8")
        with patch.object(governance_store, "DEC_COLUMNS", 6), \
                patch.object(governance_store, "DEC_MANDATORY_CELLS", 3), \
                patch.object(archive, "ROOT", self.root), \
                patch.object(archive, "PLUGIN_ROOT", self.root), \
                patch.object(archive, "_window_end_release_date", return_value=date(2026, 9, 28)):
            explain = []
            count = archive._migrate_decisions("0.1.0", "0.2.0", {}, explain_out=explain)
        self.assertEqual(count, 1, explain)
        self.assertEqual(explain[0]["reason"], "would_archive_narrative_q6")
        archived, = (self.gov / "archive" / "decisions").glob("*.md")
        content = archived.read_text(encoding="utf-8")
        self.assertIn("DEC-41", content)
        self.assertRegex(content, r"(?m)^#+ .*DEC-41.*actor")
        self.assertIn(decision.rstrip("\n"), content)
        self.assertEqual(archive._decision_narrative_title(
            ["", "DEC-41", "2026-09-01", "actor", "", "basis", ""]), "basis")

    def test_archive_routes_machine_rows_by_shape_under_reordered_header(self):
        order = [0, 1, 2, 9, 4, 5, 6, 7, 8, 3, 10]
        columns = [HEADER[index] for index in order]
        long_row = ("DEC-101", "2026-09-01", "Direct route", "", "Decision", "",
                    "Reason", "", "Owner", "FIX-084", "")
        long_line = row([long_row[index] for index in order]).strip()
        self.log.write_text(header(columns) + long_line + "\n", encoding="utf-8")
        tasks = self.gov / "archive" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "tasks-v0.38.0.md").write_text(
            "### v0.38.0\n| FIX-084 | Example | 已完成 |\n", encoding="utf-8")
        (self.gov / "plan-tracker.md").write_text(
            "### 版本路线图\n| 版本 | 状态 | 日期 |\n| --- | --- | --- |\n"
            "| 0.91.0 | 已发布 | 2026-09-28 |\n", encoding="utf-8")

        for day, content in [("2026-11-30", "Follow up FIX-084"),
                             ("2026-09-15", "Compare `a|b` for FIX-084")]:
            result = self.cli("decision-append", "--decider", "Owner",
                              "--content", content, "--date", day, "--basis", "Necessary")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        before = self.log.read_bytes()
        outside, inside = [line for line in before.splitlines() if b"decision-append" in line]
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "archive.py"),
                   "--project-root", str(self.root), "migrate", "0.1.0", "0.91.0"]
        for flags in (["--dry-run"], []):
            result = subprocess.run(command + flags, cwd=self.root, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if flags:
                self.assertEqual(self.log.read_bytes(), before)

        hot = self.log.read_bytes().splitlines()
        self.assertIn(outside, hot)
        self.assertNotIn(inside, hot)
        self.assertNotIn(long_line.encode(), hot)
        archived, = (self.gov / "archive" / "decisions").glob("*.md")
        records = archived.read_bytes()
        self.assertNotIn(outside, records)
        self.assertIn(b"> " + long_line.encode(), records)
        self.assertIn(b"> " + inside, records)
        self.assertIn("v0.38.0（关联 task 已归档）".encode(), records)
        self.assertIn("v0.91.0（narrative 行 Q6 日期窗".encode(), records)
        self.assertIn(b"## DEC-103: Compare `a|b` for FIX-084", records)

    def test_existing_warning_still_fails_standalone(self):
        self.findings("# Decisions\n")
        (self.gov / "evidence-log.md").write_text("| EVD-1 | a |\n| EVD-2 | a | b |\n",
                                                  encoding="utf-8")
        check = self.cli("check-structural-validity")
        self.assertEqual(check.returncode, 1, check.stdout)
        self.assertIn("evidence_col_mismatch", check.stdout)
