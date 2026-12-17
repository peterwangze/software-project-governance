"""FIX-689 — one read rule for the migration-guide check.

The commit hook (Step 13) and full Check 17 judge the LATEST evidence row of
a task that carries a non-empty ``用户影响:`` passage, share one field
parser (parenthesised reasons survive full-width commas), split guideword
values into the reason channel before path existence is considered, and let
the full check resolve migration-guide paths against the HOST project root.

Run:
    cd skills/software-project-governance/infra
    python -m unittest tests.test_fix689_impact_row -v
"""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import plan_impact  # noqa: E402
import user_impact_check  # noqa: E402
from plan_task_selection import _split_governance_table_row  # noqa: E402
from governance_archive_data import expand_task_ids  # noqa: E402


_REASON_BARE = "迁移指南=不需要 必须写明理由"
_REASON_WEAK = "理由不足"
_PATH_MISSING_CHECK = "路径不存在（按当前宿主项目根解析，不在独立工作目录中查找）"


def _row(evd, task, evd_type="影响分析", description="fixture description",
         fact_basis="事实依据：fixture", file_location="—",
         author="Developer", date="2026-01-01", gate="G5", notes="ok"):
    return (f"| {evd} | {task} | {evd_type} | {description} | {fact_basis} | "
            f"{file_location} | {author} | {date} | {gate} | {notes} |")


def _impact_description(exp_change, migration, prefix="",
                        obtain="plugin update", perceive="会话启动时可见"):
    return (f"目标对齐：FIX-689 差分与取行回归用例描述，长度满足三十字符门槛。"
            f"{prefix}用户影响：获得={obtain}；感知={perceive}；"
            f"体验变化={exp_change}；迁移指南={migration}")


def _description_value(description):
    """Extract the raw 迁移指南 value using the new shared extractor."""
    from governance_store import _USER_IMPACT_PASSAGE_RE
    match = _USER_IMPACT_PASSAGE_RE.search(description)
    assert match is not None, description
    return plan_impact.extract_migration_value(match.group(1))


def _entry(evd, task, description, fact_basis="事实依据：fixture",
           file_location="—", raw_line=None):
    return {"evd_id": evd, "task_id": task, "description": description,
            "fact_basis": fact_basis, "file_location": file_location,
            "raw_line": raw_line or ""}


def _parser(entries, exempted=None):
    def parse():
        return entries, list(exempted or [])
    return parse


class ParseEvidenceRowTests(unittest.TestCase):
    def test_strict_predicate_and_live_column_layout(self):
        row = _row("EVD-9001", "FIX-1",
                   description=_impact_description("是", "不需要（真实理由）"),
                   file_location="skills/x.py")
        parsed = plan_impact.parse_evidence_row(
            row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids)
        self.assertIsNotNone(parsed)
        self.assertEqual("EVD-9001", parsed["evd_id"])
        self.assertEqual("FIX-1", parsed["task_cell"])
        self.assertEqual({"FIX-1"}, parsed["task_ids"])
        self.assertEqual("影响分析", parsed["evd_type"])
        self.assertIn("用户影响", parsed["description"])
        self.assertEqual("事实依据：fixture", parsed["fact_basis"])
        self.assertEqual("skills/x.py", parsed["file_location"])
        self.assertEqual(row, parsed["raw_line"])

    def test_row_without_space_after_pipe_is_not_read(self):
        row = _row("EVD-9001", "FIX-1").replace("| EVD-9001 |", "|EVD-9001 |")
        self.assertIsNone(plan_impact.parse_evidence_row(
            row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids))

    def test_old_date_shape_never_matches_a_task(self):
        # Legacy rows parked the date in the task cell.  The hook no longer
        # reads them: the task-cell fanout yields no ids, so no task matches.
        row = _row("EVD-9001", "2026-01-01", evd_type="实现")
        parsed = plan_impact.parse_evidence_row(
            row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids)
        self.assertIsNotNone(parsed)
        self.assertEqual(set(), parsed["task_ids"])
        self.assertNotIn("2026-01-01", parsed["task_ids"])

    def test_multi_task_cell_fans_out(self):
        row = _row("EVD-9002", "FIX-001,FIX-002,FIX-004~006",
                   description=_impact_description("是", "不需要（真实理由）"))
        parsed = plan_impact.parse_evidence_row(
            row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids)
        self.assertEqual({"FIX-001", "FIX-002", "FIX-004", "FIX-005",
                          "FIX-006"}, parsed["task_ids"])


class ExtractMigrationValueTests(unittest.TestCase):
    """v4 §2.1: eight parenthesis/guideword boundaries, one test each."""

    def _extract(self, value):
        description = _impact_description("是", value)
        return _description_value(description)

    def test_01_unclosed_parenthesis_keeps_the_whole_reason(self):
        self.assertEqual("不需要（存量数据不需要迁移",
                         self._extract("不需要（存量数据不需要迁移"))
        self.assertEqual(("REASON_OK", ""),
                         self._decision("不需要（存量数据不需要迁移"))

    def test_02_nested_parentheses(self):
        value = "不需要（存量（旧版）数据不迁移）"
        self.assertEqual(value, self._extract(value))
        self.assertEqual(("REASON_OK", ""), self._decision(value))

    def test_03_halfwidth_parentheses(self):
        self.assertEqual("不需要(无需迁移)", self._extract("不需要(无需迁移)"))
        self.assertEqual(("REASON_OK", ""), self._decision("不需要(无需迁移)"))

    def test_04_mixed_fullwidth_open_halfwidth_close(self):
        value = "不需要（无需迁移)"
        self.assertEqual(value, self._extract(value))
        self.assertEqual(("REASON_OK", ""), self._decision(value))

    def test_05_text_after_closing_parenthesis_is_not_reason(self):
        value = "不需要（理由）后续"
        self.assertEqual("不需要（理由）", self._extract(value))
        status, message = self._decision(value)
        self.assertEqual("REASON_WEAK", status)
        self.assertIn(_REASON_WEAK, message)

    def test_06_space_before_parenthesis_is_weak(self):
        value = "不需要 （附说明）"
        self.assertEqual(value, self._extract(value))
        status, message = self._decision(value)
        self.assertEqual("REASON_WEAK", status)

    def test_07_comma_after_guideword_is_weak_recommend_parentheses(self):
        value = "不需要，理由"
        self.assertEqual(value, self._extract(value))
        status, message = self._decision(value)
        self.assertEqual("REASON_WEAK", status)
        self.assertIn("不需要（具体理由）", message)

    def test_08_tab_inside_reason_is_ok_and_tsv_safe(self):
        value = "不需要（理由\t更多）"
        self.assertEqual(value, self._extract(value))
        self.assertEqual(("REASON_OK", ""), self._decision(value))

    def _decision(self, value):
        decision = plan_impact.migration_guide_decision(
            value, path_exists=lambda _value: False,
            missing_context="unused")
        return decision["code"], decision.get("message") or ""


class GuidewordChannelTests(unittest.TestCase):
    def _decide(self, value, exists=False):
        return plan_impact.migration_guide_decision(
            value, path_exists=lambda _value: exists,
            missing_context=lambda v: f"路径不存在: {v}")

    def test_longest_guideword_wins(self):
        cases = {
            "不需要（真实理由）": ("reason", "不需要"),
            "无需迁移": ("reason", "无需"),
            "无新增操作步骤：不涉及用户操作": ("reason", "无"),
            "暂无": ("reason", "暂无"),
            "不涉及数据迁移": ("reason", "不涉及"),
            "没有需要迁移的数据": ("reason", "没有"),
            "暂不迁移": ("reason", "暂不"),
        }
        for value, (channel, guideword) in cases.items():
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual(channel, decision["channel"])
                self.assertEqual(guideword, decision["guideword"])

    def test_placeholders_alone_stay_in_the_path_channel(self):
        for value in ("同上", "不适用", "TBD", "TODO"):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual("path", decision["channel"])
                self.assertEqual("PATH_MISSING", decision["code"])

    def test_missing_path_with_spaces_blocks(self):
        decision = self._decide("docs/no such guide.md", exists=False)
        self.assertEqual("path", decision["channel"])
        self.assertEqual("PATH_MISSING", decision["code"])
        self.assertIn("docs/no such guide.md", decision["message"])

    def test_existing_path_with_spaces_passes(self):
        # v4 §2.11: the old sed cut at the first space; the shared parser
        # keeps the complete value so a real guide path is accepted.
        decision = self._decide("docs/my guide.md", exists=True)
        self.assertEqual("path", decision["channel"])
        self.assertEqual("PASS", decision["status"])

    def test_leading_slash_path_uses_lstrip_semantics(self):
        decision = self._decide("/project/CHANGELOG.md", exists=True)
        self.assertEqual("PASS", decision["status"])

    def test_guideword_only_reason_is_bare(self):
        for value in ("不需要", "无需", "暂无", "不涉及"):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual("REASON_BARE", decision["code"])
                self.assertIn(_REASON_BARE, decision.get("message", ""))

    def test_placeholder_reasons_are_weak(self):
        for value in ("不需要（附说明）", "不需要（见上）", "不需要（同上）",
                      "不需要（略）", "不需要（无）", "不需要（待补）",
                      "不需要（N/A）", "不需要（理由）", "不需要（同前）",
                      "不需要（如上）", "不需要（暂无）", "不需要（不适用）",
                      "不需要（TBD）", "不需要（TODO）"):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual("REASON_WEAK", decision["code"])
                self.assertIn(_REASON_WEAK, decision["message"])

    def test_lowercase_placeholders_are_weak(self):
        # R0 P3-3: the placeholder comparison is case-insensitive.
        for value in ("不需要（n/a）", "不需要（tbd）", "不需要（todo）"):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual("REASON_WEAK", decision["code"])

    def test_real_reasons_pass(self):
        for value in ("不需要（无需迁移）", "无需迁移", "无数据迁移",
                      "不需要（存量账本不改写、历史事件不迁移）",
                      "无需迁移数据：升级/回退都不涉及数据",
                      "无新增操作步骤：用户无需额外操作"):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertEqual("PASS", decision["status"], decision)

    def test_guideword_prefixed_real_path_is_a_known_limitation(self):
        # v4 §2.3: a value starting with a guideword enters the reason
        # channel even when it is a real path.  Zero live occurrences.
        decision = self._decide("无/foo.md", exists=True)
        self.assertEqual("reason", decision["channel"])
        self.assertEqual("PASS", decision["status"])
        self.assertNotEqual("path", decision["channel"])

    def test_placeholder_constant_is_pinned(self):
        expected = {"附说明", "见上", "同上", "同前", "如上", "暂无", "略",
                    "无", "待补", "不适用", "TBD", "TODO", "N/A", "理由"}
        self.assertEqual(expected, set(plan_impact.MIGRATION_REASON_PLACEHOLDERS))
        self.assertEqual({"NA"}, {plan_impact.normalize_migration_reason("N/A")})
        self.assertFalse(plan_impact.migration_reason_quality("N/A"))
        self.assertFalse(plan_impact.migration_reason_quality("附说明"))
        self.assertTrue(plan_impact.migration_reason_quality("无需迁移"))


class JudgeSplitRootTests(unittest.TestCase):
    """v3 §3.3 / v4 §1.3: rule 6 follows migration_root; rules 1–4 do not."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix689-roots-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.product = self.base / "plugin"
        self.host = self.base / "host"
        self.product.mkdir()
        self.host.mkdir()

    def test_rule6_uses_migration_root_not_product_root(self):
        (self.host / "docs").mkdir()
        (self.host / "docs" / "guide.md").write_text("guide\n",
                                                     encoding="utf-8")
        description = _impact_description("是", "docs/guide.md")
        verdict = plan_impact.judge_user_impact_row(
            description, "skills/x.py", self.product,
            migration_root=self.host)
        self.assertEqual("PASS", verdict["status"], verdict)

        only_plugin = self.product / "docs"
        only_plugin.mkdir()
        (only_plugin / "guide.md").write_text("guide\n", encoding="utf-8")
        verdict = plan_impact.judge_user_impact_row(
            description, "skills/x.py", self.product,
            migration_root=self.base / "empty-host")
        self.assertEqual("BLOCKING", verdict["status"], verdict)
        self.assertEqual("PATH_MISSING", verdict["code"])
        self.assertIn(_PATH_MISSING_CHECK, verdict["issues"][0])
        self.assertIn(str((self.base / "empty-host").resolve()),
                      verdict["issues"][0])

    def test_rule6_defaults_to_product_root(self):
        (self.product / "docs").mkdir()
        (self.product / "docs" / "guide.md").write_text("guide\n",
                                                        encoding="utf-8")
        verdict = plan_impact.judge_user_impact_row(
            _impact_description("是", "docs/guide.md"), "skills/x.py",
            self.product)
        self.assertEqual("PASS", verdict["status"], verdict)

    def test_rules_1_to_4_keep_using_product_root(self):
        # Rule 4 reads file_location only; rule 1–3 read the description.
        verdict = plan_impact.judge_user_impact_row(
            _impact_description("否", "不需要"), "CHANGELOG.md",
            self.host, migration_root=self.product)
        self.assertEqual("WARN", verdict["status"], verdict)
        self.assertIn("体验变化=否", verdict["issues"][0])

    def test_exp_change_prefix_yes_is_breaking(self):
        for value in ("是-需迁移指南", "是-有说明（见下文）", "是"):
            with self.subTest(value=value):
                verdict = plan_impact.judge_user_impact_row(
                    _impact_description(value, "不需要"), "skills/x.py",
                    self.product)
                self.assertEqual("BLOCKING", verdict["status"], verdict)
                self.assertEqual("REASON_BARE", verdict["code"])

    def test_empty_migration_field_blocks_hook_decision(self):
        # R0 P2-4(a) / v3 §6: 体验变化=是 with an empty (or absent) 迁移指南
        # is a hook block (REASON_BARE box), not an allow.
        descriptions = (
            _impact_description("是", ""),
            ("目标对齐：空迁移字段的钩子判定用例，长度满足三十字符门槛。"
             "用户影响：获得=plugin update；感知=会话启动时可见；体验变化=是"),
        )
        for description in descriptions:
            with self.subTest(description=description[-12:]):
                decision = plan_impact.evaluate_migration_guide(
                    description, path_exists=lambda _value: False,
                    missing_context="unused")
                self.assertEqual("BLOCKING", decision["status"], decision)
                self.assertEqual("REASON_BARE", decision["code"])
                self.assertIn("迁移指南 为空", decision["message"])

    def test_missing_non_migration_subfields_do_not_block_hook_decision(self):
        description = ("目标对齐：缺子字段的迁移无关用例描述，长度满足三十字符。"
                       "用户影响：体验变化=是；迁移指南=不需要")
        verdict = plan_impact.judge_user_impact_row(
            description, "skills/x.py", self.product)
        self.assertEqual("FAIL", verdict["status"])
        self.assertIn("获得=", verdict["issues"][0])


class LatestCarrierTests(unittest.TestCase):
    """v3 §2.2/2.3 / v4 §1.4: latest carrier, synthesis scope, exemptions."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix689-carrier-")
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.evidence = self.root / "evidence-log.md"

    def _write(self, rows):
        self.evidence.write_text("\n".join(rows) + "\n", encoding="utf-8")

    def _check(self, entries, exempted=None, product_root=None):
        return plan_impact.check_user_impact(
            product_root=product_root or self.root,
            parse_impact_analysis_entries_with_exemptions=_parser(
                entries, exempted),
            evidence_path=self.evidence,
            split_governance_table_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids)

    def test_review_row_later_than_entry_supersedes_and_is_synthesized(self):
        good = _impact_description("是", "不需要（存量数据不迁移）")
        bad = _impact_description("是", "不需要")
        self._write([
            _row("EVD-9001", "FIX-1", description=bad),
            _row("EVD-9002", "FIX-1", evd_type="代码审查", description=good),
        ])
        result = self._check([_entry("EVD-9001", "FIX-1", bad)])
        self.assertTrue(result["pass"], result["entries"])
        self.assertEqual(1, len(result["entries"]))
        self.assertEqual("EVD-9002", result["entries"][0]["evd_id"])
        self.assertEqual("REASON_OK", result["entries"][0]["code"])
        self.assertEqual(1, result["latest_wins_superseded"])
        self.assertEqual(1, result["latest_carrier_synthesized"])
        self.assertEqual("EVD-9002", result["latest_carrier_evd"]["FIX-1"])

    def test_earlier_good_later_bad_blocks(self):
        good = _impact_description("是", "不需要（存量数据不迁移）")
        bad = _impact_description("是", "不需要")
        self._write([
            _row("EVD-9001", "FIX-1", description=good),
            _row("EVD-9002", "FIX-1", description=bad),
        ])
        result = self._check([
            _entry("EVD-9001", "FIX-1", good),
            _entry("EVD-9002", "FIX-1", bad),
        ])
        self.assertFalse(result["pass"])
        self.assertEqual(["EVD-9002"],
                         [entry["evd_id"] for entry in result["entries"]])
        self.assertEqual("BLOCKING", result["entries"][0]["status"])
        self.assertEqual(1, result["latest_wins_superseded"])
        self.assertEqual(0, result["latest_carrier_synthesized"])

    def test_later_fieldless_row_never_supersedes(self):
        good = _impact_description("是", "不需要（存量数据不迁移）")
        self._write([
            _row("EVD-9001", "FIX-1", description=good),
            _row("EVD-9002", "FIX-1", description="no user impact field"),
        ])
        result = self._check([
            _entry("EVD-9001", "FIX-1", good),
            _entry("EVD-9002", "FIX-1", "no user impact field"),
        ])
        self.assertFalse(result["pass"])
        self.assertEqual([("EVD-9001", "PASS"), ("EVD-9002", "FAIL")],
                         [(e["evd_id"], e["status"]) for e in result["entries"]])
        self.assertEqual(0, result["latest_wins_superseded"])

    def test_correction_row_does_not_join_carrier_competition(self):
        good = _impact_description("是", "不需要（存量数据不迁移）")
        bad = _impact_description("是", "不需要")
        correction_basis = ("事实依据：fixture （机器写入：governance-store "
                            "evidence-append op-0123456789abcdef0123456789abcdef；"
                            "schema v1；corrects=EVD-9001）")
        self._write([
            _row("EVD-9001", "FIX-1", description=good),
            _row("EVD-9002", "FIX-1", description=bad,
                 fact_basis=correction_basis),
        ])
        result = self._check([
            _entry("EVD-9001", "FIX-1", good),
            _entry("EVD-9002", "FIX-1", bad, fact_basis=correction_basis),
        ])
        self.assertEqual("EVD-9001", result["latest_carrier_evd"]["FIX-1"])
        self.assertEqual("EVD-9002", result["entries"][1]["evd_id"])
        self.assertEqual(0, result["latest_carrier_synthesized"])

    def test_scan_returns_task_correction_rows_separately(self):
        # R0 P2-4(b): correction rows never compete for the carrier, but the
        # hook receives them (physical order) for its intrinsic judgment.
        good = _impact_description("是", "不需要（存量数据不迁移）")
        bad = _impact_description("是", "不需要")
        correction_basis = ("事实依据：fixture （机器写入：governance-store "
                            "evidence-append op-0123456789abcdef0123456789abcdef；"
                            "schema v1；corrects=EVD-9001）")
        self._write([
            _row("EVD-9001", "FIX-1", description=good),
            _row("EVD-9002", "FIX-1", description=bad,
                 fact_basis=correction_basis),
            _row("EVD-9003", "FIX-9", description=bad,
                 fact_basis=correction_basis),
        ])
        carriers, correction_rows = plan_impact.scan_user_impact_rows(
            self.evidence, task_ids={"FIX-1"},
            split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids)
        self.assertEqual("EVD-9001", carriers["FIX-1"]["evd_id"])
        self.assertEqual(["EVD-9002"],
                         [row["evd_id"] for row in correction_rows])

    def test_multi_task_fanout_without_hot_task_falls_back_to_entry_logic(self):
        # R0 P3-7 / R2 P3-D (R1 §二.1 boundary): when an ENTRY's task cell is
        # the WHOLE multi-task string (FIX-999,FIX-998), the carrier keyed by
        # the fanned-out ids can never match it; nothing is synthesized and
        # the original per-entry judgment stands.
        bad = _impact_description("是", "不需要")
        good = _impact_description("是", "不需要（存量数据不迁移）")
        whole = "FIX-999,FIX-998"
        row_bad = _row("EVD-9001", "FIX-1", description=bad)
        row_whole = _row("EVD-9002", whole, description=good)
        self._write([row_bad, row_whole])
        result = self._check([
            _entry("EVD-9001", "FIX-1", bad, raw_line=row_bad),
            _entry("EVD-9002", whole, good, raw_line=row_whole),
        ])
        self.assertFalse(result["pass"])
        self.assertEqual(
            [("EVD-9001", "BLOCKING"), ("EVD-9002", "PASS")],
            [(entry["evd_id"], entry["status"])
             for entry in result["entries"]])
        self.assertEqual(0, result["latest_carrier_synthesized"])
        self.assertEqual({"FIX-1": "EVD-9001"}, result["latest_carrier_evd"])

    def test_multi_task_cell_synthesizes_for_each_task(self):
        good = _impact_description("是", "不需要（存量数据不迁移）")
        bad = _impact_description("是", "不需要")
        self._write([
            _row("EVD-8900", "FIX-1", description=bad),
            _row("EVD-8901", "FIX-2", description=bad),
            _row("EVD-9001", "FIX-1,FIX-2", evd_type="代码审查",
                 description=good),
        ])
        result = self._check([
            _entry("EVD-8900", "FIX-1", bad),
            _entry("EVD-8901", "FIX-2", bad),
        ])
        # One multi-task review carrier supersedes both task entries and is
        # synthesized once per task (v3 §5.2 #3).
        self.assertEqual(2, len(result["entries"]))
        self.assertEqual({"FIX-1", "FIX-2"},
                         {entry["task_id"] for entry in result["entries"]})
        self.assertEqual(2, result["latest_wins_superseded"])
        self.assertEqual(2, result["latest_carrier_synthesized"])
        self.assertEqual({"FIX-1": "EVD-9001", "FIX-2": "EVD-9001"},
                         result["latest_carrier_evd"])

    def test_completed_task_history_is_never_synthesized(self):
        bad = _impact_description("是", "不需要")
        self._write([_row("EVD-2967", "FIX-686", description=bad)])
        exempted = [{"evd_id": "EVD-2967", "task_id": "FIX-686",
                     "status": "✅ committed"}]
        result = self._check([], exempted=exempted)
        self.assertTrue(result["pass"])
        self.assertEqual([], result["entries"])
        self.assertEqual(0, result["latest_carrier_synthesized"])
        self.assertEqual(exempted, result["historical_exempted"])

    def test_non_hot_task_history_is_never_synthesized(self):
        bad = _impact_description("是", "不需要")
        self._write([_row("EVD-9001", "FIX-999", description=bad)])
        result = self._check([])
        self.assertTrue(result["pass"])
        self.assertEqual(0, result["latest_carrier_synthesized"])

    def test_exempted_latest_carrier_falls_back_to_latest_non_exempt(self):
        old_bad = _impact_description("是", "不需要")
        exempt_bad = _impact_description("是", "不需要（附说明）")
        self._write([
            _row("EVD-9001", "FIX-1", description=old_bad),
            _row("EVD-9002", "FIX-1", description=exempt_bad),
        ])
        exempted = [{"evd_id": "EVD-9002", "task_id": "FIX-1",
                     "status": "✅ committed"}]
        result = self._check(
            [_entry("EVD-9001", "FIX-1", old_bad)], exempted=exempted)
        self.assertEqual("EVD-9001", result["latest_carrier_evd"]["FIX-1"])
        self.assertEqual(0, result["latest_carrier_synthesized"])
        self.assertFalse(result["pass"])
        self.assertEqual("REASON_BARE", result["entries"][0]["code"])

    def test_no_carrier_keeps_original_entry_logic(self):
        fieldless = "no user impact field"
        self._write([_row("EVD-9001", "FIX-1", description=fieldless)])
        result = self._check([_entry("EVD-9001", "FIX-1", fieldless)])
        self.assertFalse(result["pass"])
        self.assertEqual("FAIL", result["entries"][0]["status"])
        self.assertNotIn("FIX-1", result["latest_carrier_evd"])

    def test_duplicate_evd_number_last_physical_row_wins(self):
        bad = _impact_description("是", "不需要")
        good = _impact_description("是", "不需要（真实理由）")
        self._write([
            _row("EVD-9001", "FIX-1", description=bad),
            _row("EVD-9001", "FIX-1", description=good),
        ])
        result = self._check([
            _entry("EVD-9001", "FIX-1", bad,
                   raw_line=_row("EVD-9001", "FIX-1", description=bad)),
            _entry("EVD-9001", "FIX-1", good,
                   raw_line=_row("EVD-9001", "FIX-1", description=good)),
        ])
        self.assertEqual("EVD-9001", result["latest_carrier_evd"]["FIX-1"])
        self.assertEqual(1, result["latest_wins_superseded"])
        self.assertTrue(result["pass"], result["entries"])


class ParityVectorTests(unittest.TestCase):
    """v3 §5.2 #10: one vector list, hook decision vs full check, same verdict."""

    VECTORS = [
        "不需要",
        "不需要。",
        "不需要（真实理由）",
        "不需要（无需迁移）",
        "不需要(无需迁移)",
        "不需要（无需迁移)",
        "不需要（存量（旧版）数据不迁移）",
        "不需要（存量数据不需要迁移",
        "不需要 （附说明）",
        "不需要（见上）",
        "不需要（同上）",
        "不需要（略）",
        "不需要（无）",
        "不需要（无迁移）",
        "不需要（待补）",
        "不需要（N/A）",
        "不需要（理由）",
        "不需要，理由",
        "无需迁移",
        "无需迁移数据：升级/回退都不涉及数据",
        "无新增操作步骤：用户不需要额外操作",
        "不涉及数据迁移",
        "没有需要迁移的数据",
        "暂不迁移",
        "暂无",
        "同上",
        "不适用",
        "TBD",
        "TODO",
        "docs/no such guide.md",
        "project/CHANGELOG.md",
        "project/CHANGELOG.md。",
        "/project/CHANGELOG.md",
        "docs/my guide.md",
        "docs/my guide.md。",
        "",
    ]

    def test_hook_and_full_check_agree_on_every_vector(self):
        with tempfile.TemporaryDirectory(prefix="fix689-parity-") as td:
            root = Path(td)
            (root / "project").mkdir()
            (root / "project" / "CHANGELOG.md").write_text("log\n",
                                                           encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "my guide.md").write_text("guide\n",
                                                       encoding="utf-8")
            for value in self.VECTORS:
                with self.subTest(value=value):
                    description = _impact_description("是", value)
                    # R0 P3-9: the hook side must go through the helper's
                    # own _path_exists (three-root string semantics), not a
                    # test-local lookalike.
                    decision = plan_impact.evaluate_migration_guide(
                        description,
                        path_exists=lambda candidate: (
                            user_impact_check._path_exists(
                                candidate, [str(root)])),
                        missing_context=lambda candidate: (
                            f"迁移指南路径不存在: {candidate}"))
                    entry = _entry("EVD-9001", "FIX-1", description)
                    result = plan_impact.check_user_impact(
                        product_root=root,
                        parse_impact_analysis_entries_with_exemptions=_parser(
                            [entry]),
                        migration_root=root)
                    hook_blocks = decision["status"] != "PASS"
                    check_blocks = not result["pass"]
                    self.assertEqual(hook_blocks, check_blocks,
                                     (value, decision, result["entries"]))


class RealHelperSmokeTests(unittest.TestCase):
    """DEC-596 (1): a real-infra smoking gun, not a manifest directory check."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix689-helper-")
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.package = self.root / "package"
        (self.package / "project").mkdir(parents=True)
        (self.package / "project" / "CHANGELOG.md").write_text(
            "log\n", encoding="utf-8")
        self.evidence = self.root / "evidence-log.md"
        self.helper = _INFRA_DIR / "user_impact_check.py"

    def test_helper_file_exists_in_the_real_infra_tree(self):
        self.assertTrue(self.helper.is_file(),
                        "persistent signal for DEC-596 (1) is missing")

    def _run(self, description, task="FIX-689"):
        self.evidence.write_text(
            _row("EVD-9001", task, description=description) + "\n",
            encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(self.helper),
             "--evidence", str(self.evidence), "--task", task,
             "--search-root", str(self.package), "--format", "tsv"],
            cwd=str(self.root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60, check=False)

    def _tsv(self, stdout):
        values = {}
        for line in stdout.splitlines():
            key, _, value = line.partition("\t")
            values[key] = value
        return values

    def test_reason_ok_fixture_allows(self):
        proc = self._run(_impact_description("是", "不需要（真实理由）"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        values = self._tsv(proc.stdout)
        self.assertEqual("ALLOW", values.get("STATUS"))
        self.assertEqual("REASON_OK", values.get("CODE"))
        self.assertEqual("EVD-9001", values.get("EVD"))

    def test_bare_fixture_blocks(self):
        proc = self._run(_impact_description("是", "不需要"))
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        values = self._tsv(proc.stdout)
        self.assertEqual("BLOCK", values.get("STATUS"))
        self.assertEqual("REASON_BARE", values.get("CODE"))

    def test_path_fixture_uses_the_search_root(self):
        proc = self._run(_impact_description("是", "project/CHANGELOG.md"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        values = self._tsv(proc.stdout)
        self.assertEqual("ALLOW", values.get("STATUS"))
        self.assertEqual("PATH_OK", values.get("CODE"))

    def test_sentence_punctuation_after_path_allows(self):
        # DEC-593 named the "path followed by sentence punctuation" edge;
        # the shared extractor strips the trailing 。 before path lookup.
        (self.package / "docs").mkdir()
        (self.package / "docs" / "my guide.md").write_text(
            "guide\n", encoding="utf-8")
        for value in ("project/CHANGELOG.md。", "docs/my guide.md。"):
            with self.subTest(value=value):
                proc = self._run(_impact_description("是", value))
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                values = self._tsv(proc.stdout)
                self.assertEqual("ALLOW", values.get("STATUS"))
                self.assertEqual("PATH_OK", values.get("CODE"))

    def test_allow_code_comes_from_the_carrier_not_a_correction_row(self):
        # R2 P2-A: the ALLOW code must come from the selected carrier.  A
        # non-blocking correction row (here 体验变化=否 -> NOT_BREAKING) must
        # not overwrite the carrier's PATH_OK in the TSV.
        correction_basis = (
            "事实依据：fixture （机器写入：governance-store evidence-append "
            "op-0123456789abcdef0123456789abcdef；schema v1；"
            "corrects=EVD-9001）")
        self.evidence.write_text("\n".join([
            _row("EVD-9001", "FIX-689",
                 description=_impact_description("是", "project/CHANGELOG.md")),
            _row("EVD-9002", "FIX-689",
                 description=_impact_description("否", "不需要"),
                 fact_basis=correction_basis),
        ]) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(self.helper),
             "--evidence", str(self.evidence), "--task", "FIX-689",
             "--search-root", str(self.package), "--format", "tsv"],
            cwd=str(self.root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60, check=False)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        values = self._tsv(proc.stdout)
        self.assertEqual("ALLOW", values.get("STATUS"))
        self.assertEqual("PATH_OK", values.get("CODE"))
        self.assertEqual("EVD-9001", values.get("EVD"))

    def test_tab_in_reason_is_sanitized_into_one_line(self):
        proc = self._run(_impact_description("是", "不需要（理由\t更多）"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        for line in proc.stdout.splitlines():
            self.assertEqual(1, line.count("\t"))

    def test_missing_evidence_file_is_tool_failure(self):
        self.evidence.unlink(missing_ok=True)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(self.helper),
             "--evidence", str(self.evidence), "--task", "FIX-689",
             "--format", "tsv"],
            cwd=str(self.root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60, check=False)
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)


class BindingLayerTests(unittest.TestCase):
    """v4 §1.3 / v4a §2: the binding layer passes the host root; no leaks."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix689-binding-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.host = self.base / "host"
        (self.host / ".governance").mkdir(parents=True)

    def _plan(self):
        return "\n".join(["# plan", "", "## 项目配置",
                          "- **Profile**: standard", ""])

    def test_01_override_rebinds_host_paths_in_a_subprocess(self):
        # R3 note 7: verify the sparse-.governance tolerance explicitly.
        (self.host / ".governance" / "evidence-log.md").write_text(
            "", encoding="utf-8")
        (self.host / ".governance" / "plan-tracker.md").write_text(
            self._plan(), encoding="utf-8")
        script = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import workflow_project_roots as paths\n"
            "paths._apply_project_root_override(sys.argv[2])\n"
            "print(json.dumps({\n"
            "  'HOST': str(paths.HOST_PROJECT_ROOT),\n"
            "  'EVIDENCE': str(paths.EVIDENCE_PATH),\n"
            "  'PARENT_PARENT': str(paths.EVIDENCE_PATH.parent.parent),\n"
            "  'SAMPLE': str(paths.SAMPLE_PATH),\n"
            "  'GOVERNANCE': str(paths.GOVERNANCE_DIR),\n"
            "}))\n")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script,
             str(_INFRA_DIR), str(self.host)],
            cwd=str(self.base), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(str(self.host.resolve()), payload["HOST"])
        self.assertEqual(str((self.host / ".governance" /
                              "evidence-log.md").resolve()), payload["EVIDENCE"])
        self.assertEqual(payload["HOST"], payload["PARENT_PARENT"])
        self.assertEqual(str((self.host / ".governance" /
                              "plan-tracker.md").resolve()), payload["SAMPLE"])
        self.assertEqual(str((self.host / ".governance").resolve()),
                         payload["GOVERNANCE"])

    def _evidence(self, value):
        row = _row("EVD-9100", "FIX-689",
                   description=_impact_description("是", value),
                   file_location="skills/x.py")
        return row + "\n"

    def test_02_rule6_follows_host_root_and_never_nested_governance(self):
        import delivery_check_bindings
        (self.host / ".governance" / "evidence-log.md").write_text(
            self._evidence("project/fix689-host-only-guide.md"),
            encoding="utf-8")
        (self.host / ".governance" / "plan-tracker.md").write_text(
            self._plan(), encoding="utf-8")
        (self.host / "project").mkdir()
        (self.host / "project" / "fix689-host-only-guide.md").write_text(
            "guide\n", encoding="utf-8")
        result = self._call_binding(delivery_check_bindings)
        self.assertTrue(result["pass"], result["entries"])
        self.assertEqual("PATH_OK", result["entries"][0]["code"])

        # Same value, host copy removed: the real plugin root has
        # project/CHANGELOG.md, so a product-root resolution would PASS;
        # a BLOCKING verdict proves rule 6 used the host root.
        (self.host / ".governance" / "evidence-log.md").write_text(
            self._evidence("project/CHANGELOG.md"), encoding="utf-8")
        self.assertTrue((_INFRA_DIR.parent.parent.parent /
                         "project" / "CHANGELOG.md").is_file())
        result = self._call_binding(delivery_check_bindings)
        self.assertFalse(result["pass"], result["entries"])
        self.assertEqual("BLOCKING", result["entries"][0]["status"])
        self.assertEqual("PATH_MISSING", result["entries"][0]["code"])

    def _call_binding(self, delivery_check_bindings):
        paths, values = None, None
        import workflow_project_roots as paths_mod
        paths = paths_mod
        values = {
            "HOST_PROJECT_ROOT": self.host.resolve(),
            "EVIDENCE_PATH": (self.host / ".governance" /
                              "evidence-log.md").resolve(),
            "SAMPLE_PATH": (self.host / ".governance" /
                            "plan-tracker.md").resolve(),
            "GOVERNANCE_DIR": (self.host / ".governance").resolve(),
        }
        with contextlib.ExitStack() as stack:
            for name, value in values.items():
                stack.enter_context(mock.patch.object(paths, name, value))
            return delivery_check_bindings.check_user_impact()

    def test_03_cwd_never_searches_parent_governance(self):
        from resolve_entry import resolve_host_root
        sub = self.host / "sub"
        sub.mkdir()
        original = Path.cwd()
        self.addCleanup(lambda: __import__("os").chdir(original))
        import os
        os.chdir(sub)
        self.assertEqual(sub.resolve(), resolve_host_root(None))
        self.assertEqual(self.host.resolve(),
                         resolve_host_root(str(self.host)))

    def test_04_migration_root_none_falls_back_to_product_root(self):
        (self.host / "project").mkdir()
        guide = self.host / "project" / "CHANGELOG.md"
        guide.write_text("log\n", encoding="utf-8")
        description = _impact_description("是", "project/CHANGELOG.md")
        entry = _entry("EVD-9001", "FIX-1", description)
        # v4a §2.1: case 4 stays wrapped in the four path patches too, so any
        # indirect ``paths`` read sees the fixture values and is restored on
        # exit (no process-level state may leak).
        import workflow_project_roots as paths
        values = {
            "HOST_PROJECT_ROOT": self.host.resolve(),
            "EVIDENCE_PATH": (self.host / ".governance" /
                              "evidence-log.md").resolve(),
            "SAMPLE_PATH": (self.host / ".governance" /
                            "plan-tracker.md").resolve(),
            "GOVERNANCE_DIR": (self.host / ".governance").resolve(),
        }
        with contextlib.ExitStack() as stack:
            for name, value in values.items():
                stack.enter_context(mock.patch.object(paths, name, value))
            result = plan_impact.check_user_impact(
                product_root=self.host,
                parse_impact_analysis_entries_with_exemptions=_parser([entry]),
                migration_root=None)
        self.assertTrue(result["pass"], result["entries"])
        self.assertEqual("PASS", result["entries"][0]["status"])


class DisclosureSurfaceTests(unittest.TestCase):
    def test_section_17_prints_both_counters_even_when_zero(self):
        from health_delivery_sections import section_17_user_impact
        result = {
            "entries": [], "blocking": [], "pass": True,
            "historical_exempted": [], "latest_wins_superseded": 0,
            "latest_carrier_synthesized": 0,
        }
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            section_17_user_impact(lambda: result)
        text = out.getvalue()
        self.assertIn("Latest-wins superseded (entries only): 0", text)
        self.assertIn("Latest carriers synthesized (outside entries): 0", text)

    def test_cli_prints_both_counters(self):
        from governance_fact_cli import cmd_check_user_impact
        result = {
            "entries": [], "blocking": [], "pass": True,
            "historical_exempted": [], "latest_wins_superseded": 3,
            "latest_carrier_synthesized": 2,
        }
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cmd_check_user_impact(None, check_user_impact=lambda: result)
        text = out.getvalue()
        self.assertIn("Latest-wins superseded (entries only): 3", text)
        self.assertIn("Latest carriers synthesized (outside entries): 2", text)


if __name__ == "__main__":
    unittest.main()
