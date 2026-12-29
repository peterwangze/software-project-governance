"""REL-108 S8b/S8c/S8d — task-table reads, the completion set, triage output.

S8b: ``get_all_task_ids`` reads through the single parse source (an ID in
the SECOND column is a live task row), a broken task table records a parse
error instead of passing silently, and the two orphan exits share the WARN
label + the first-10 cap.

S8c: one completion set (live rows by the completion predicate + both
archive readers + flow units mapped by ``task_id``) drives the dependency
analysis and the conflict check; the wholesale unit-ID replacement is gone.

S8d: the triage OUTPUT narrows the version chain to at most three entries
and states only the intersecting files per conflict; the record file keeps
the full data; a missing task row is reported as ``task_row_missing``.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s8_completion.py -v
"""

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_VW = _INFRA_DIR / "verify_workflow.py"
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import change_triage as ct  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import governance_fact_cli as fact_cli  # noqa: E402
import ledger_identifiers as ledger  # noqa: E402
from governance_archive_data import GovernanceDataSource  # noqa: E402

_ANCHOR = "0123456789abcdef0123456789abcdef"

_TRACKER = """\
# Plan Tracker

### 版本路线图

| 版本 | 状态 | 预计日期 | 核心范围 |
|------|------|---------|---------|
| 0.1.0 | 已发布 | 2026-01-01 | base |
| 0.2.0 | 已发布 | 2026-02-01 | current |
| 0.3.0 | 规划 | 2026-03-01 | planned-next |
| 0.4.0 | 规划 | 2026-04-01 | later |
| 0.5.0 | 规划 | 2026-05-01 | last |

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-100 | done row | — | 0.1.0 | closed | ✅ 完成 |
| **P2** | FIX-101 | active row | — | 0.2.0 | open | ⏳ 待执行 |
| **P2** | FIX-125 | anchored committed row | — | 0.2.0 | open | committed 已发布 (2026-09-01)〔op-{anchor}〕 |
| **P2** | FIX-126 | hand committed row | — | 0.2.0 | open | committed 待发 |
| **P2** | FIX-127 | completion-word row | — | 0.2.0 | open | 已完成 |
| **P2** | FIX-103 | paused row | — | 0.2.0 | open | ⏸ 暂停 (2026-01-01) |
| **P2** | FIX-102 | blocked row | FIX-100 | 0.2.0 | open | ⛔ BLOCKED_BY FIX-100 |
| **P2** | UX-001 | self-invented row | — | 0.2.0 | open | ⏳ 待执行 |
| **P2** | DATA-002 | self-invented dep | — | 0.2.0 | open | ⏳ 待执行 |
""".format(anchor=_ANCHOR)

_TARGET_FILE = "skills/software-project-governance/infra/x.py"



def _mkdtemp(case, prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    case.addCleanup(shutil.rmtree, path, True)
    return path


def _gov_dir(tmpdir):
    gov = Path(tmpdir) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text("# Evidence Log\n\n", encoding="utf-8")
    (gov / "plan-tracker.md").write_text(_TRACKER, encoding="utf-8")
    return gov


def _write_archive_index(gov, *ids):
    archive = gov / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    rows = "\n".join("| {0} | ✅ 完成 | 0.1.0 |".format(i) for i in ids)
    (archive / "index.md").write_text(
        "# Archive\n\n## Task 索引\n\n| ID | 状态 | 版本 |\n"
        "|----|------|------|\n" + rows + "\n", encoding="utf-8")


def _write_archive_tasks(gov, task_id):
    archive = gov / "archive" / "tasks"
    archive.mkdir(parents=True, exist_ok=True)
    # 10 cells: the archive reader's 状态 column is index 9 (first-column ID).
    (archive / "v0.1.0.md").write_text(
        "# v0.1.0\n\n| ID | 事项 | 负责人 | 依赖 | 目标版本 | 闭环路径 | 审查人 | 证据 | 备注 | 状态 |\n"
        "|---|---|---|---|---|---|---|---|---|---|\n"
        "| {0} | t | v | s | o | w | x | y | z | 已完成 |\n".format(task_id),
        encoding="utf-8")


def _write_record(gov, task_id, files):
    rec = gov / "change-triage"
    rec.mkdir(parents=True, exist_ok=True)
    (rec / (task_id + ".json")).write_text(
        json.dumps({"task_id": task_id, "files": files}, ensure_ascii=False),
        encoding="utf-8")


def _triage(gov, **overrides):
    kwargs = {
        "task_id": "FIX-700",
        "title": "new product task",
        "priority": "P2",
        "target_version": "未规划版本",
        "depends_on": [],
        "files": [_TARGET_FILE],
        "reason": "REL-108 S8 fixture",
        "plan_tracker_text": _TRACKER,
        "current_version": "0.2.0",
        "governance_dir": gov,
    }
    kwargs.update(overrides)
    return ct.run_triage(**kwargs)


class TaskTableReadTests(unittest.TestCase):
    """S8b — the hot task-table read goes through the single parse source."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8b_")
        self.gov = _gov_dir(self.tmpdir)

    def test_get_all_task_ids_reads_id_in_second_column(self):
        ds = GovernanceDataSource(self.gov)
        self.assertEqual(
            ds.get_all_task_ids(),
            {"FIX-100", "FIX-101", "FIX-102", "FIX-103", "FIX-125",
             "FIX-126", "FIX-127", "UX-001", "DATA-002"})
        self.assertEqual(ds.task_table_parse_error, "")

    def test_sequential_ids_orphans_exclude_live_rows(self):
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n"
            "| EVD-001 | FIX-101 | note |\n"
            "| EVD-002 | FIX-100 | note |\n", encoding="utf-8")
        result = ledger.check_sequential_ids(
            governance_dir=self.gov,
            data_source=lambda: GovernanceDataSource(self.gov))
        self.assertEqual(result["orphan_evidence_refs"], [])
        self.assertEqual(result["task_table_parse_error"], "")

    def test_corrupted_task_table_reports_parse_error(self):
        (self.gov / "plan-tracker.md").write_bytes(b"| \xff\xfe | \xff |\n")
        ds = GovernanceDataSource(self.gov)
        self.assertEqual(ds.get_all_task_ids(), set())
        self.assertTrue(ds.task_table_parse_error)
        result = ledger.check_sequential_ids(
            governance_dir=self.gov,
            data_source=lambda: GovernanceDataSource(self.gov))
        self.assertTrue(result["task_table_parse_error"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                fact_cli.cmd_check_sequential_ids(
                    object(), check_sequential_ids=lambda: result)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("task_table_parse_error", out.getvalue())

    def test_orphan_two_exits_share_warn_label_and_cap(self):
        orphans = ["FIX-{0}".format(800 + n) for n in range(12)]
        (self.gov / "evidence-log.md").write_text(
            "| EVD-001 | " + ", ".join(orphans) + " | note |\n", encoding="utf-8")
        result = ledger.check_sequential_ids(
            governance_dir=self.gov, data_source=lambda: GovernanceDataSource(self.gov))
        aggregate = io.StringIO()
        with contextlib.redirect_stdout(aggregate):
            ledger._print_sequential_id_check(result)
        self.assertIn("[WARN]", aggregate.getvalue())
        self.assertIn("and 2 more", aggregate.getvalue())
        self.assertIn("FIX-800", aggregate.getvalue())
        self.assertNotIn("FIX-810", aggregate.getvalue())

        standalone = io.StringIO()
        with contextlib.redirect_stdout(standalone):
            with self.assertRaises(SystemExit) as ctx:
                fact_cli.cmd_check_sequential_ids(
                    object(), check_sequential_ids=lambda: result)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("[WARN]", standalone.getvalue())
        self.assertIn("and 2 more", standalone.getvalue())


class SequentialIdBaselineTests(unittest.TestCase):
    def setUp(self):
        self.gov = _gov_dir(_mkdtemp(self, "sequential-baseline-"))
        (self.gov / "plan-tracker.md").write_text(
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "|---|---|---|---|---|---|---|\n"
            "| P2 | FIX-101 | Test | — | x | x | dev |\n", encoding="utf-8")
        self.ev = self.gov / "evidence-log.md"
        self.ev.write_text("| EVD-001 | FIX-999 | note |\n", encoding="utf-8")
        (self.gov / "risk-log.md").write_text("| RISK-001 | FIX-999 |\n", encoding="utf-8")
        self.file = self.gov / "sequential-id-baseline.json"

    def read(self):
        return ledger.check_sequential_ids(
            governance_dir=self.gov, data_source=lambda: GovernanceDataSource(self.gov))

    def standalone(self, print_baseline=False):
        from argparse import Namespace
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                fact_cli.cmd_check_sequential_ids(
                    Namespace(print_baseline=print_baseline), check_sequential_ids=self.read)
            except SystemExit as exc:
                return exc.code, stdout.getvalue(), stderr.getvalue()
        return 0, stdout.getvalue(), stderr.getvalue()

    def approve_fixture(self):
        code, out, _ = self.standalone(True)
        self.assertEqual(code, 0)
        proposal = json.loads(out)
        self.assertFalse(self.file.exists())
        proposal.update(basis="DEC-001", notes="approved fixture")
        self.save(proposal)
        return proposal

    def save(self, data):
        self.file.write_text(json.dumps(data), encoding="utf-8")

    def faces(self, code, issues):
        result = self.read()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ledger._print_sequential_id_check(result), issues)
        status, standalone, _ = self.standalone()
        self.assertEqual(status, code)
        return [out.getvalue(), standalone]

    def test_same_count_different_histories_identify_different_new_source(self):
        first = self.approve_fixture()
        self.assertEqual(first["orphan_task"], {"FIX-999": 2})
        self.ev.write_text("| EVD-001 | FIX-999 |\n| EVD-002 | FIX-999, FIX-999 |\n", encoding="utf-8")
        for old, expected in (("EVD-001", "EVD-002"), ("EVD-002", "EVD-001")):
            first["source_witnesses"]["orphan_task"]["FIX-999"] = [["EVD", old], ["RISK", "RISK-001"]]
            self.save(first)
            for output in self.faces(1, 0):
                line = next(s for s in output.splitlines() if "[WARN]" in s and "FIX-999" in s)
                self.assertIn("净超 1", line)
                self.assertIn("见证对照新增来源 " + expected, line)
                self.assertIn("RISK-001", line)
        del first["source_witnesses"]
        self.save(first)
        for output in self.faces(1, 0):
            self.assertIn("无法唯一指出新增来源", output)

    def test_suppressed_pruned_and_unknown_are_independent(self):
        config = self.approve_fixture()
        self.faces(0, 0)
        self.ev.write_text("| EVD-001 | ZNEW-919, DEC-001 |\n", encoding="utf-8")
        for out in self.faces(1, 0):
            self.assertIn("可修剪", out)
            self.assertIn("FIX-999", out)
            self.assertIn("ZNEW-919", out)
        config["non_task_prefixes"] = ["ZNEW"]
        self.save(config)
        for out in self.faces(0, 0):
            self.assertNotIn("[WARN]", out)
            self.assertIn("DEC-001", out)
        self.assertEqual(json.loads(self.standalone(True)[1])["basis"], "DEC-001")

    def test_invalid_core_and_bad_single_witness_have_distinct_effects(self):
        config = self.approve_fixture()
        self.ev.write_text("| EVD-001 | FIX-999 |\n| EVD-002 | FIX-999 |\n", encoding="utf-8")
        config["source_witnesses"]["orphan_task"]["FIX-999"] = [["EVD", "RISK-001"]] * 2
        self.save(config)
        for out in self.faces(1, 0):
            self.assertIn("净超 1", out)
            self.assertIn("source_witnesses.orphan_task.FIX-999", out)
        config["non_task_prefixes"] = ["FIX"]
        self.save(config)
        for out in self.faces(1, 0):
            self.assertIn("non_task_prefixes", out)
            self.assertIn("净超 3", out)
        code, out, err = self.standalone(True)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["orphan_task"]["FIX-999"], 3)
        self.assertIn("non_task_prefixes", err)
        self.file.write_text('{"schema":1,"schema":2}', encoding="utf-8")
        self.assertIn("schema", self.standalone(True)[2])

    def test_non_json_constants_in_optional_witness_invalidate_the_whole_allowance(self):
        config = self.approve_fixture()
        config["source_witnesses"]["orphan_task"]["FIX-999"] = None
        valid = json.dumps(config)
        self.file.write_text(valid, encoding="utf-8")
        for output in self.faces(0, 0):
            self.assertIn("source_witnesses.orphan_task.FIX-999", output)
            self.assertIn("存量：引用 2 处", output)

        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                self.file.write_text(valid.replace("null", constant), encoding="utf-8")
                for output in self.faces(1, 0):
                    self.assertIn("FIX-999 净超 2 处", output)
                    self.assertIn(constant, output)
                code, stdout, stderr = self.standalone(True)
                self.assertEqual(code, 0)
                proposal = json.loads(stdout)
                self.assertEqual(proposal["basis"], "")
                self.assertEqual(proposal["notes"], "")
                self.assertEqual(proposal["orphan_task"], {"FIX-999": 2})
                self.assertIn(constant, stderr)
                self.assertIn(str(self.file), stderr)

    def test_replaced_and_moved_sources_use_only_the_net_count(self):
        _write_archive_index(self.gov)
        cold = self.gov / "archive" / "evidence" / "evidence-v0.1.0.md"
        cold.parent.mkdir()
        baseline = self.approve_fixture()
        cold.write_bytes(self.ev.read_bytes())
        self.faces(0, 0)
        self.ev.write_text("", encoding="utf-8")
        self.faces(0, 0)
        (self.gov / "risk-log.md").write_text("", encoding="utf-8")
        self.ev.write_text("| EVD-002 | FIX-999 |\n", encoding="utf-8")
        self.faces(0, 0)
        self.ev.write_text("| EVD-002 | FIX-999 |\n| EVD-003 | FIX-999, FIX-999 |\n", encoding="utf-8")
        for out in self.faces(1, 0):
            self.assertIn("净超 1 处", out)
            self.assertIn("见证对照新增来源 EVD-002、EVD-003", out)
        self.assertEqual(json.loads(self.file.read_bytes()), baseline)

    def test_unusable_witness_leaves_other_tokens_witness_intact(self):
        self.ev.write_text("| EVD-001 | FIX-999, ZNEW-919 |\n", encoding="utf-8")
        proposal = self.approve_fixture()
        proposal["source_witnesses"]["orphan_task"]["FIX-999"] = None
        self.save(proposal)
        self.ev.write_text("| EVD-001 | FIX-999, ZNEW-919 |\n| EVD-002 | FIX-999, ZNEW-919 |\n",
                           encoding="utf-8")
        for out in self.faces(1, 0):
            orphan, unknown = [s for s in out.splitlines() if "[WARN]" in s]
            self.assertIn("无法唯一指出新增来源", orphan)
            self.assertIn("ZNEW-919", unknown)
            self.assertIn("见证对照新增来源 EVD-002", unknown)

    def test_quick_status_ignores_verdict_words_in_the_approved_basis(self):
        from quickscan_selector import parse_engine_sections, segment_states
        from health_governance_sections import section_13_sequential_ids
        proposal = self.approve_fixture()
        proposal["basis"] = "DEC-001（对上次 [WARN] 的复核）"
        self.save(proposal)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            count = section_13_sequential_ids(self.read, ledger._print_sequential_id_check)
        segment = next(s for s in segment_states(parse_engine_sections(out.getvalue())) if s.check_id == "13")
        self.assertEqual((segment.state, count), ("PASS", 0))
        self.assertEqual(json.loads(self.standalone(True)[1])["basis"], proposal["basis"])

    def test_gap_sets_and_unreadable_task_table(self):
        self.ev.write_text("| EVD-001 | FIX-101 |\n| EVD-003 | FIX-101 |\n", encoding="utf-8")
        for filename, fam in (("decision-log.md", "DEC"), ("risk-log.md", "RISK")):
            (self.gov / filename).write_text(f"| {fam}-001 | note |\n| {fam}-003 | note |\n", encoding="utf-8")
        self.faces(1, 2)
        proposal = self.approve_fixture()
        self.assertEqual(proposal["gaps"], {"DEC": [2], "EVD": [2], "RISK": [2]})
        for out in self.faces(0, 0):
            self.assertNotIn("[WARN]", out)
        (self.gov / "plan-tracker.md").write_bytes(b"\xff")
        code, out, err = self.standalone(True)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("task_table_parse_error", err)



class LedgerReferenceClassificationTests(unittest.TestCase):
    def setUp(self):
        self.gov = _gov_dir(_mkdtemp(self, "ledger-references-"))

    def read(self):
        return ledger.check_sequential_ids(
            governance_dir=self.gov, data_source=lambda: GovernanceDataSource(self.gov))

    def test_references_use_formal_rows_and_registered_identities(self):
        plan = self.gov / "plan-tracker.md"
        with plan.open("a", encoding="utf-8") as stream:
            stream.write(
                "\n### 需求跟踪矩阵\n\n| **需求ID** | 说明 |\n|---|---|\n"
                "| `REQ-117` | also mentions REQ-118 |\n| UX-001 | live task wins |\n"
                "| 其它编号 | 说明 |\n|---|---|\n| REQ-119 | another table |\n"
                "| 需求ID | mentioned as data inside that table |\n| REQ-121 | still unrelated |\n"
                "\n### 说明\n\n```md\n| 需求ID | 说明 |\n|---|---|\n| REQ-120 | example |\n```\n")
        original_plan = plan.read_text(encoding="utf-8")
        compound = "REVIEW-FIX-562-CODE-R1-E-11"
        (self.gov / "evidence-log.md").write_text(
            f"| EVD-FIX-247 | UX-001,REQ-117,REQ-118,REQ-119,REQ-120,REQ-121,{compound},"
            "AUDIT-015~017, TRIAGE-FIX-555, EVD-FIX-247 | note ZBAD-001 |\n"
            "| EVD-002 | FIX-999 | repeated in another row |\n", encoding="utf-8")
        (self.gov / "decision-log.md").write_text(
            f"# DEC-777 mentions ZBAD-002\n| DEC-001 | RISK-008，DEC-009 / {compound} | FIX-999 |\n"
            "```md\n| DEC-099 | ZBAD-003 |\n```\n", encoding="utf-8")
        (self.gov / "risk-log.md").write_text(
            "| RISK-001 | FIX-999, FIX-999, RECO-007, ZQ-217 |\n"
            '| field | {"some": "ZBAD-004"} |\n', encoding="utf-8")
        groups = self.read()["reference_classes"]
        self.assertEqual(set(groups["task"]["sources"]), {"UX-001"})
        self.assertEqual(set(groups["requirement"]["sources"]), {"REQ-117"})
        self.assertEqual(set(groups["other"]["sources"]), {
            compound, "TRIAGE-FIX-555", "EVD-FIX-247", "DEC-009", "RISK-008", "RECO-007"})
        missing = groups["orphan_task"]
        self.assertEqual(set(missing["sources"]), {
            "REQ-118", "REQ-119", "REQ-120", "REQ-121", "FIX-999", "AUDIT-015", "AUDIT-016", "AUDIT-017"})
        self.assertEqual(missing["sources"]["FIX-999"],
                         [("DEC", "DEC-001"), ("EVD", "EVD-002"), ("RISK", "RISK-001")])
        self.assertEqual((missing["tokens"], missing["locations"]), (8, 10))
        self.assertEqual(groups["unregistered"]["sources"], {"ZQ-217": [("RISK", "RISK-001")]})
        plan.write_text(original_plan.split("### 需求跟踪矩阵")[0], encoding="utf-8")
        changed = self.read()["reference_classes"]
        self.assertIn("REQ-117", changed["orphan_task"]["sources"])
        self.assertEqual(changed["requirement"]["sources"], {})


    def test_classification_matches_identifiers_outside_words_and_versions(self):
        from task_priority import iter_reference_tokens

        text = ("OpenSSL-3.0.13／MySQL-8.0.36，TLS-1.3，libABC-12，"
                "参考FIX-100，REQ-145.7、UX-001.2、AUDIT-016-REVIEW / REVIEW-FIX-562-CODE-R1-E-11、ZNEW-009.")
        (self.gov / "decision-log.md").write_text("| DEC-001 | " + text + " |\n", encoding="utf-8")
        groups = self.read()["reference_classes"]
        self.assertEqual(set(groups["unregistered"]["sources"]), {"ZNEW-009"})
        self.assertEqual(set(groups["task"]["sources"]), {"FIX-100", "UX-001"})
        self.assertEqual(set(groups["orphan_task"]["sources"]), {"REQ-145", "AUDIT-016"})
        self.assertEqual(set(groups["other"]["sources"]), {"REVIEW-FIX-562-CODE-R1-E-11"})
        legacy = [match[0] for match in iter_reference_tokens("参考FIX-100，AUDIT-016-REVIEW", simple_only=True)]
        self.assertEqual(legacy, ["FIX-100", "AUDIT-016"])

    def test_markdown_code_examples_do_not_supply_registrations_or_ledger_rows(self):
        plan = self.gov / "plan-tracker.md"
        with plan.open("a", encoding="utf-8") as stream:
            stream.write("\n## 表格示例\n\n    | 需求ID | 示例 |\n    |---|---|\n    | REQ-919 | 样例 |\n"
                         "\n  | **需求ID** | 说明 |\n  |---|---|\n  | REQ-920 | 正式 |\n")
        (self.gov / "decision-log.md").write_text(
            "  | DEC-001 | REQ-919，REQ-920 |\n\n    | DEC-002 | ZNEW-002 |\n", encoding="utf-8")
        (self.gov / "risk-log.md").write_text(
            " \t| RISK-001 | ZNEW-003 |\n\n   | RISK-002 | ZNEW-004 |\n", encoding="utf-8")
        groups = self.read()["reference_classes"]
        self.assertEqual(groups["requirement"]["sources"], {"REQ-920": [("DEC", "DEC-001")]})
        self.assertEqual(groups["orphan_task"]["sources"], {"REQ-919": [("DEC", "DEC-001")]})
        self.assertEqual(groups["unregistered"]["sources"], {"ZNEW-004": [("RISK", "RISK-002")]})

    def test_cold_sources_and_hot_copy_share_one_row_identity(self):
        _write_archive_index(self.gov, "DATA-927")
        _write_archive_tasks(self.gov, "DATA-927")
        cold = self.gov / "archive" / "evidence" / "evidence-v0.1.0.md"
        cold.parent.mkdir()
        rows = "| EVD-FIX-247 | DATA-927, FIX-999, FIX-999 |\n"
        cold.write_text(rows + "| EVD-014 | FIX-999 |\n", encoding="utf-8")
        (self.gov / "evidence-log.md").write_text(rows, encoding="utf-8")
        expected = [("EVD", "EVD-014"), ("EVD", "EVD-FIX-247")]
        groups = self.read()["reference_classes"]
        self.assertEqual(groups["orphan_task"]["sources"]["FIX-999"], expected)
        self.assertIn("DATA-927", groups["task"]["sources"])
        (self.gov / "evidence-log.md").write_text("", encoding="utf-8")
        self.assertEqual(self.read()["reference_classes"], groups)
        (self.gov / "archive" / "index.md").unlink()
        self.assertFalse(any(group["tokens"] for group in self.read()["reference_classes"].values()))

    def test_registered_identities_take_priority_over_a_local_non_task_prefix(self):
        from task_priority import classify_ledger_reference, iter_reference_tokens
        terms = iter_reference_tokens("REG-101 REG-102 REG-103 REG-104")
        groups = [classify_ledger_reference(t, {"REG-101"}, {"REG-101", "REG-102"}, {"REG"})
                  for t in terms]
        self.assertEqual(groups, ["task", "requirement", "other", "other"])

    def test_dependency_projection_keeps_compound_receipts_out_of_the_graph(self):
        from task_priority import parse_task_dependencies
        cell = "REVIEW-FIX-562-CODE-R1-E-11，REQ-117 / RISK-001，REQ-117, TRIAGE-FIX-555, FIX-123✅"
        plan = _TRACKER.replace("| FIX-101 | active row | — |", f"| FIX-101 | active row | {cell} |")
        task = next(t for t in parse_task_dependencies(plan) if t.task_id == "FIX-101")
        self.assertEqual(task.dependencies, ("REQ-117", "FIX-123"))
        self.assertEqual(task.cross_entity_refs, ("RISK-001",))



    def test_intake_and_task_table_use_the_shared_simple_reference_projection(self):
        from unittest.mock import patch
        import task_priority
        from change_triage import classify_dep_refs

        receipt = "REVIEW-FIX-562-CODE-R1-E-11"
        clause = "REQ-145.7.2"
        cell = f"{receipt}, {clause}, RISK-039, ZNEW-919, REQ-145"
        plan = _TRACKER.replace("| FIX-101 | active row | — |", f"| FIX-101 | active row | {cell} |")
        with patch.object(task_priority, "iter_reference_tokens", wraps=task_priority.iter_reference_tokens) as read:
            task, = (t for t in task_priority.parse_task_dependencies(plan) if t.task_id == "FIX-101")
            self.assertTrue(read.called)
            read.reset_mock()
            intake = classify_dep_refs(cell)
            self.assertTrue(read.called)
        self.assertEqual(task.dependencies, ("REQ-145",))
        self.assertEqual(intake["deps"], list(task.dependencies))
        self.assertEqual(intake["cross_entity_refs"], ["RISK-039"])
        self.assertEqual(intake["unregistered_prefix_deps"], ["ZNEW-919"])
        self.assertEqual([h["matched_ids"] for h in intake["dependency_entry_hints"]], [[], ["REQ-145"]])

        # An explicitly registered unit may have the same spelling as a receipt.
        exact = classify_dep_refs(receipt, unit_ids={receipt})
        self.assertEqual(exact["deps"], [receipt])
        self.assertEqual(exact["exact_units"], [receipt])
        self.assertEqual(exact["dependency_entry_hints"], [])


class CompletionSetTests(unittest.TestCase):
    """S8c — §K2 rule two as one function."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8c_")
        self.gov = _gov_dir(self.tmpdir)

    def test_live_rows_use_the_completion_predicate(self):
        done = ct.completed_task_ids(_TRACKER, self.gov)
        self.assertIn("FIX-100", done)      # ✅ row
        self.assertIn("FIX-125", done)      # anchored committed (FIX-393)
        self.assertIn("FIX-127", done)      # status cell exactly 「已完成」
        self.assertNotIn("FIX-101", done)   # active row
        self.assertNotIn("FIX-126", done)   # hand-written committed, no anchor

    def test_archive_index_reader_contributes(self):
        _write_archive_index(self.gov, "FIX-900")
        self.assertIn("FIX-900", ct.completed_task_ids(_TRACKER, self.gov))

    def test_archive_tasks_reader_contributes(self):
        _write_archive_index(self.gov, "FIX-899")
        _write_archive_tasks(self.gov, "FIX-901")
        done = ct.completed_task_ids(_TRACKER, self.gov)
        self.assertIn("FIX-901", done)

    def test_flow_units_map_by_task_id(self):
        done = ct.completed_task_ids(
            _TRACKER, self.gov,
            flow_units=[{"flow_unit_id": "loop.alpha",
                         "task_id": "FIX-902",
                         "runtime_status": "completed"}])
        self.assertIn("FIX-902", done)
        self.assertNotIn("loop.alpha", done)

    def test_flow_units_require_all_units_completed(self):
        done = ct.completed_task_ids(
            _TRACKER, self.gov,
            flow_units=[
                {"flow_unit_id": "loop.b1", "task_id": "FIX-903",
                 "runtime_status": "completed"},
                {"flow_unit_id": "loop.b2", "task_id": "FIX-903",
                 "runtime_status": "active"},
            ])
        self.assertNotIn("FIX-903", done)

    def test_unit_closed_task_row_still_says_in_progress(self):
        """E31: units closed, row missed the write-back — completed."""
        done = ct.completed_task_ids(
            _TRACKER, self.gov,
            flow_units=[{"flow_unit_id": "loop.c",
                         "task_id": "FIX-101",
                         "runtime_status": "completed"}])
        self.assertIn("FIX-101", done)


class ConflictInFlightTests(unittest.TestCase):
    """S8c — the conflict check consumes the completion set."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8cc_")
        self.gov = _gov_dir(self.tmpdir)

    def test_archived_task_without_units_is_not_a_conflict(self):
        _write_archive_index(self.gov, "FIX-900")
        _write_record(self.gov, "FIX-900", [_TARGET_FILE])
        summary = _triage(self.gov)
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["analysis"]["conflicts"], [])

    def test_both_archive_sources_are_excluded(self):
        _write_archive_index(self.gov, "FIX-900")
        _write_archive_tasks(self.gov, "FIX-901")
        _write_record(self.gov, "FIX-900", [_TARGET_FILE])
        _write_record(self.gov, "FIX-901", [_TARGET_FILE])
        summary = _triage(self.gov)
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["analysis"]["conflicts"], [])

    def test_active_incomplete_task_still_conflicts(self):
        _write_record(self.gov, "FIX-101", [_TARGET_FILE])
        summary = _triage(self.gov)
        conflicts = summary["analysis"]["conflicts"]
        self.assertEqual([c["task_id"] for c in conflicts], ["FIX-101"])

    def test_mixed_unit_task_still_conflicts(self):
        _write_record(self.gov, "FIX-903", [_TARGET_FILE])
        summary = _triage(
            self.gov,
            flow_units=[
                {"flow_unit_id": "loop.m1", "task_id": "FIX-903",
                 "runtime_status": "completed"},
                {"flow_unit_id": "loop.m2", "task_id": "FIX-903",
                 "runtime_status": "active"},
            ])
        conflicts = summary["analysis"]["conflicts"]
        self.assertEqual([c["task_id"] for c in conflicts], ["FIX-903"])

    def test_completed_unit_task_no_longer_conflicts(self):
        _write_record(self.gov, "FIX-904", [_TARGET_FILE])
        summary = _triage(
            self.gov,
            flow_units=[{"flow_unit_id": "loop.done", "task_id": "FIX-904",
                         "runtime_status": "completed"}])
        self.assertEqual(summary["analysis"]["conflicts"], [])


class TriageOutputTests(unittest.TestCase):
    """S8d — the triage output caliber."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8d_")
        self.gov = _gov_dir(self.tmpdir)

    def test_conflict_entry_lists_only_intersecting_files(self):
        other = "skills/software-project-governance/infra/other.py"
        _write_record(self.gov, "FIX-101", [_TARGET_FILE, other])
        summary = _triage(self.gov)
        entry = summary["analysis"]["conflicts"][0]
        self.assertEqual(entry["files"], [_TARGET_FILE])
        record = json.loads(
            (self.gov / "change-triage" / "FIX-700.json").read_text(encoding="utf-8"))
        self.assertIn(other, record["analysis"]["conflicts"][0]["files"])

    def test_unanchored_committed_conflict_carries_remedy(self):
        _write_record(self.gov, "FIX-126", [_TARGET_FILE])
        summary = _triage(self.gov)
        entry = summary["analysis"]["conflicts"][0]
        self.assertEqual(entry["task_id"], "FIX-126")
        self.assertIn("anchor", json.dumps(entry, ensure_ascii=False))
        self.assertIn("task-row-update", json.dumps(entry, ensure_ascii=False))
        self.assertIn("FIX-393", entry.get("reason", ""))

    def test_output_version_chain_at_most_three(self):
        summary = _triage(self.gov, target_version="0.4.0")
        chain = summary["analysis"]["priority_context"]["version_chain"]
        self.assertLessEqual(len(chain), 3)
        versions = [row["version"] for row in chain]
        self.assertIn("0.2.0", versions)
        self.assertIn("0.4.0", versions)
        record = json.loads(
            (self.gov / "change-triage" / "FIX-700.json").read_text(encoding="utf-8"))
        self.assertEqual(
            len(record["analysis"]["priority_context"]["version_chain"]), 5)

    def test_success_output_reports_task_row_missing(self):
        summary = _triage(self.gov)
        self.assertFalse(summary.get("error"), summary)
        self.assertIs(summary.get("task_row_missing"), True)


class TaskRowPresentTests(unittest.TestCase):
    """S8d negative control: an existing row reports no missing hint."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8dp_")
        self.gov = _gov_dir(self.tmpdir)

    def test_existing_row_is_not_reported_missing(self):
        summary = _triage(self.gov, task_id="FIX-101", title="active row")
        self.assertFalse(summary.get("error"), summary)
        self.assertIs(summary.get("task_row_missing"), False)
        self.assertNotIn("task_row_remedy", summary)


class UnifiedCompletionPredicateTests(unittest.TestCase):
    """CR0-03 / ruling 3 (S8c cases 10-12): one predicate, both faces.

    (c) never overrides a live row that is NOT completed, so a contradicting
    archive claim keeps the task in flight on BOTH faces and each face says
    why. Exact-「已完成」 rows satisfy the predicate everywhere.
    """

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8u_")
        self.gov = _gov_dir(self.tmpdir)

    def _assert_both_faces_in_flight(self, task_id, summary):
        self.assertIn(task_id, summary["analysis"]["dependency"]["blocked_by"])
        self.assertIn(task_id, [c["task_id"] for c in summary["analysis"]["conflicts"]])
        contradiction = summary["analysis"]["dependency"]["status_contradictions"]
        self.assertTrue(any(task_id in line and "状态矛盾" in line
                            for line in contradiction), contradiction)
        entry = next(c for c in summary["analysis"]["conflicts"]
                     if c["task_id"] == task_id)
        self.assertIn("状态矛盾", entry.get("reason", ""))

    def test_in_progress_row_beats_archive_claim_on_both_faces(self):
        _write_archive_index(self.gov, "FIX-101")
        _write_record(self.gov, "FIX-101", [_TARGET_FILE])
        summary = _triage(self.gov, depends_on=["FIX-101"])
        self.assertFalse(summary.get("error"), summary)
        self._assert_both_faces_in_flight("FIX-101", summary)

    def test_blocked_row_beats_archive_claim_on_both_faces(self):
        _write_archive_index(self.gov, "FIX-102")
        _write_record(self.gov, "FIX-102", [_TARGET_FILE])
        summary = _triage(self.gov, depends_on=["FIX-102"])
        self.assertFalse(summary.get("error"), summary)
        self._assert_both_faces_in_flight("FIX-102", summary)

    def test_completion_word_row_satisfies_both_faces(self):
        _write_record(self.gov, "FIX-127", [_TARGET_FILE])
        summary = _triage(self.gov, depends_on=["FIX-127"])
        self.assertFalse(summary.get("error"), summary)
        self.assertNotIn("FIX-127", summary["analysis"]["dependency"]["blocked_by"])
        self.assertEqual(summary["analysis"]["conflicts"], [])

    def test_paused_row_beats_archive_claim_on_both_faces(self):
        # CR1-07 (design case 11, the 暂停 class): the branch (c) veto covers
        # paused rows exactly like in-progress ones.
        _write_archive_index(self.gov, "FIX-103")
        _write_record(self.gov, "FIX-103", [_TARGET_FILE])
        summary = _triage(self.gov, depends_on=["FIX-103"])
        self.assertFalse(summary.get("error"), summary)
        self._assert_both_faces_in_flight("FIX-103", summary)

    def test_partly_closed_units_do_not_beat_the_archive_claim(self):
        # CR1-07: units exist but NOT all are completed — (b) does not fire,
        # so (c) stays vetoed by the unfinished row (design case 10 tail).
        _write_archive_index(self.gov, "FIX-101")
        _write_record(self.gov, "FIX-101", [_TARGET_FILE])
        summary = _triage(self.gov, depends_on=["FIX-101"], flow_units=[
            {"flow_unit_id": "p1", "task_id": "FIX-101",
             "runtime_status": "completed"},
            {"flow_unit_id": "p2", "task_id": "FIX-101",
             "runtime_status": "active"}])
        self.assertFalse(summary.get("error"), summary)
        self._assert_both_faces_in_flight("FIX-101", summary)

    def test_archive_claim_does_not_override_live_incomplete_row(self):
        _write_archive_index(self.gov, "FIX-101")
        done = ct.completed_task_ids(_TRACKER, self.gov)
        self.assertNotIn("FIX-101", done)


class DependencyFaceCoverageTests(unittest.TestCase):
    """CR0-03: the dependency face's three resolutions at the triage level."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8dc_")
        self.gov = _gov_dir(self.tmpdir)

    def test_archived_task_without_row_resolves_via_archive_tasks_reader(self):
        _write_archive_index(self.gov, "FIX-899")
        _write_archive_tasks(self.gov, "FIX-901")
        summary = _triage(self.gov, depends_on=["FIX-901"])
        self.assertFalse(summary.get("error"), summary)
        dependency = summary["analysis"]["dependency"]
        self.assertEqual(dependency["archive_resolved_deps"], ["FIX-901"])
        self.assertNotIn("FIX-901", dependency["blocked_by"])

    def test_hot_in_progress_dep_with_all_units_completed_is_satisfied(self):
        summary = _triage(
            self.gov, depends_on=["FIX-101"],
            flow_units=[{"flow_unit_id": "u1", "task_id": "FIX-101",
                         "runtime_status": "completed"}])
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["analysis"]["dependency"]["blocked_by"], [])

    def test_self_invented_dep_blocks_and_is_hinted(self):
        summary = _triage(self.gov, depends_on=["DATA-002"])
        self.assertFalse(summary.get("error"), summary)
        dependency = summary["analysis"]["dependency"]
        self.assertIn("DATA-002", dependency["blocked_by"])
        self.assertIn("DATA-002", dependency["unregistered_prefix_deps"])


class VersionChainNoSynthesisTests(unittest.TestCase):
    """CR0-09: no fake roadmap rows in the output chain."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8v_")
        self.gov = _gov_dir(self.tmpdir)

    def test_off_roadmap_target_is_not_synthesized(self):
        summary = _triage(self.gov, target_version="0.9.0")
        self.assertFalse(summary.get("error"), summary)
        versions = [row["version"] for row in
                    summary["analysis"]["priority_context"]["version_chain"]]
        self.assertNotIn("0.9.0", versions)
        self.assertLessEqual(len(versions), 3)
        self.assertIn("0.2.0", versions)


class CompletionMarkConflictTests(unittest.TestCase):
    """CR0-12 (b): the AUDIT-169/FEAT-112 ✅ shape at the conflict level."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8ck_")
        self.gov = _gov_dir(self.tmpdir)

    def test_checkmark_row_does_not_conflict(self):
        _write_record(self.gov, "FIX-100", [_TARGET_FILE])
        summary = _triage(self.gov)
        self.assertEqual(summary["analysis"]["conflicts"], [])


class ParseErrorFaceTests(unittest.TestCase):
    """CR0-04 / CR0-12 (c): a broken task table reports "not evaluated".

    Both exits must stop printing the two PASS lines that the empty task set
    used to satisfy: no "all completed tasks have evidence", no "all
    cross-referenced task IDs exist" — those readings are not made.
    """

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8pe_")
        self.gov = _gov_dir(self.tmpdir)
        (self.gov / "plan-tracker.md").write_bytes(b"| \xff\xfe |\xff|\n")

    def _result(self):
        return ledger.check_sequential_ids(
            governance_dir=self.gov,
            data_source=lambda: GovernanceDataSource(self.gov))

    def test_aggregate_face_reports_unevaluated(self):
        result = self._result()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger._print_sequential_id_check(result)
        text = out.getvalue()
        self.assertIn("task_table_parse_error", text)
        self.assertIn("[WARN]", text)
        self.assertIn("未评估", text)
        self.assertNotIn("[PASS] All completed tasks have evidence", text)
        self.assertNotIn("[PASS] All cross-referenced task IDs exist", text)

    def test_standalone_face_reports_unevaluated_and_fails(self):
        result = self._result()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                fact_cli.cmd_check_sequential_ids(
                    object(), check_sequential_ids=lambda: result)
        self.assertEqual(ctx.exception.code, 1)
        text = out.getvalue()
        self.assertIn("未评估", text)
        self.assertNotIn("[PASS] All completed tasks have evidence", text)
        self.assertNotIn("[PASS] All cross-referenced task IDs exist", text)


class TriageReplayOutputTests(unittest.TestCase):
    """CR0-08: the replay path carries task_row_missing / task_row_remedy."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8rp_")
        self.root = Path(self.tmpdir)
        self.gov = _gov_dir(self.tmpdir)
        subprocess.run(["git", "init", "-q", str(self.root)], env=clean_git_env(),
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(_VW), "change-triage",
             "--project-root", str(self.root), "--demand-source", "machine-signal",
             "--acceptance", "Observed in the scoped file", *args],
            env=clean_git_env(), capture_output=True, text=True, encoding="utf-8", timeout=180)

    def _args(self, task_id, title="t"):
        return ("--task", task_id, "--title", title, "--priority", "P2",
                "--version", "未规划版本", "--files", "src/x.py", "--reason", "r")

    def test_replay_output_carries_missing_hint(self):
        first = self._cli(*self._args("NEW-900"))
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        replay = self._cli(*self._args("NEW-900"))
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        payload = json.loads(replay.stdout)
        self.assertTrue(payload["replayed"])
        self.assertIs(payload["task_row_missing"], True)
        self.assertIn("task_row_remedy", payload)

    def test_replay_with_existing_row_reports_false(self):
        # FIX-721 (P11): FIX-101's task-table title is "active row"; reusing the
        # id requires the matching title (mismatched-title reuse is refused).
        args = self._args("FIX-101", "active row")
        first = self._cli(*args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        replay = self._cli(*args)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        payload = json.loads(replay.stdout)
        self.assertIs(payload["task_row_missing"], False)
        self.assertNotIn("task_row_remedy", payload)


if __name__ == "__main__":
    unittest.main()
