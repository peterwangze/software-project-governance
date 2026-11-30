"""REL-108 S23 (FIX-472) — task-row status reading and back-anchoring.

The frozen cells: 本仓形态取自 r0 第一、三节，消费形态取自 r1 第三节——路径分别是
``.governance/materials/FIX-472/samples-status-cells-r0.md`` 与
``.governance/materials/FIX-472/samples-status-cells-r1.md``；只保留状态记号、词形与格序，任务号、评审发现号、范围名、日期与过程叙述都是占位，不含消费项目状态格原文。One guard compares the two
entry points cell by cell:

  * ``task_priority.read_task_state`` — the ONE state reader (six ordered
    rules ①–⑥, first hit wins);
  * ``task_row_update.detect_row_state`` — the writer entry, same verdict;
  * the reading-side completion predicate equals "read is completed, or ①";
  * the anchored-completion predicate equals rule ①;
  * ``plan_status._status_is_writer_committed_cell`` equals the same rule.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s23_row_state.py -q
"""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from checks import loop_receipts as loop_receipts_mod  # noqa: E402
import loop_workflow  # noqa: E402
import plan_status  # noqa: E402
import task_priority as tp  # noqa: E402
import task_row_update as tru  # noqa: E402

ANCHOR = "op-" + "5" * 32

# ── Frozen forms: repository (section one/three, 23 de-duplicated shapes) ───

REPO_FORMS = [
    "✅ committed",
    "🔄 进行中",
    "triaged",
    "review",
    "approved",
    "✅ 完成",
    "✅ committed（fbcadce7，G6/R0 独立复审，Ubuntu 和 Windows 的两个原跳过方法均实际通过）",
    "✅ committed（a9629c52，G6/R3 独立签核，矛盾证据拒绝且零写，正常收据可消费）",
    "✅ committed（3d07d879，私有域及共享域原生对照与 Linux 独立复核通过）",
    "✅ committed（177981cb，六个真实提问，p50 22.547 秒、p95 31.115 秒；EVD-2328）",
    "✅ committed（0b1a739，四份外部输入及架构基线独立通过）",
    "✅ committed（a6b108b，精确树 Windows/Linux 同输入 24 单元通过，EVD-2322）",
    "✅ committed（0cabedb，原生 G6/R2 与双平台 CI 45108575644 均通过）",
    "✅ committed（d99e6ea，Ubuntu/Windows CI 45108575644 已通过）",
    "✅ 已验收（REVIEW-AUDIT-169-R1；Codex 4/4、DSH 可比 1/2，开发与取证独占成本缺测）",
    "✅ committed（5aceac7，Ubuntu/Windows CI 45108575644 已通过）",
    "✅ committed（79b5ea9）",
    "✅ committed（b9c0f30）",
    "✅ 已完成（REVIEW-FEAT-112-R0-RELEASE-REVIEWER）",
    "✅ committed（3f29bb6）",
    "✅ committed（5f89a09，EVD-2217）",
    "✅ committed（3a440f9，EVD-2220）",
    "✅ committed（**已发布 2026-10-24——tag v0.99.0〔c8e59ec，GO 用户批准〕已推送 origin**；"
    "范围盘点含 FIX-444/445 历史暂停恢复边界澄清〔DEC-370 解堵〕；FIX-458 漏 bump 热修闭环"
    "〔master CI 复绿〕；发布后遗留：FIX-459 同批承载） 〔op-ecad5062aa824c11b4d70e7c364843f0"
    "——2026-11-03 归档副作用修复：本行自 archive/tasks/v0.1.0~v0.99.0.md 移回热面"
    "（Check 28c 热佐证要求，EVD-2198）〕",
]

# ── Frozen forms: consumer host (section three, de-identified, 46 shapes) ───

CONSUMER_FORMS = [
    "✅ <TEXT>",
    "✅ <TEXT>（<VERDICT>/<n>；<GATE> <TEXT>）",
    "✅ <TEXT>（<TEXT>，待审查）",
    "✅ <TEXT>（<TEXT>：<n> <TEXT>；<TEXT> <ID> <TEXT>，<TEXT>）",
    "✅ <TEXT>（<TEXT>：<TEXT>；<TEXT> <ID>/<n> <TEXT>，<TEXT>）",
    "✅ <TEXT>（<n> <TEXT>）",
    "✅ <TEXT>（<n> <TEXT>）",
    "✅ <TEXT>（<TEXT>：<TEXT>/<TEXT>；<TEXT> <ID> <TEXT>，<TEXT>）",
    "✅ <TEXT>（<n> <TEXT>）",
    "✅ <TEXT>（<TEXT> <ID> <ROUND> <TEXT>；<TEXT> <ID>~<n>）",
    "✅ <TEXT>（<ROUND> <VERDICT>：<FINDING>/<FINDING>）",
    "✅ <TEXT>（<ROUND> <VERDICT>：<FINDING>/<FINDING>/<FINDING>/<FINDING>/"
    "<FINDING>/<FINDING>）",
    "✅ <TEXT>（<ROUND> <VERDICT>：<FINDING> + <FINDING>×<n>）",
    "✅ <TEXT>（<VERDICT>，<TEXT>=<n>）",
    "✅ <TEXT>（<ROUND> <VERDICT>：<FINDING>/<FINDING>）",
    "✅ <TEXT>（<ROUND> <VERDICT>/<n>）",
    "✅ <TEXT>（<VERDICT>/<n>）",
    "✅ <TEXT>（<VERDICT>/<n>）",
    "✅ <TEXT>（<GATE> <HEX>）",
    "✅ <TEXT>（<TEXT> <ID> <ROUND> <TEXT>；<TEXT> <ID>~<n>）",
    "✅ <TEXT>（<TEXT> <ID> <ROUND> <TEXT>；<TEXT> <ID>~<n>）",
    "✅ <TEXT>（<ID>, <ID>, <ID>~<n>）",
    "✅ <TEXT>（<ID>~<n>）",
    "✅ <TEXT>（<ID>；<TEXT><PATH><TEXT>）",
    "✅ 完成（<ROUND>/<ROUND> <TEXT>；<GATE>/<GATE> <TEXT>）",
    "✅ <ROUND> <TEXT>（<GATE>；<VERDICT>/<n>）",
    "✅ <ROUND>/<ROUND> <TEXT>（<GATE>/<GATE>；<VERDICT>/<n>）",
    "✅ <ROUND> <TEXT>（<GATE>；<VERDICT>/<n>；<ID>）；<ROUND> <TEXT>"
    "（<TEXT><ID><TEXT><ROUND>）",
    "✅ 完成（<GATE>/<GATE>/<GATE>/<GATE>；<ID>/<n>）；<TEXT>已提交 <HEX>",
    "✅ committed（<DATE>：<ROUND>–<ROUND> <TEXT>；<ROUND> <TEXT> <ROUND> "
    "<TEXT> <VERDICT>/<TEXT>=<n>；<GATE> <TEXT><ID><TEXT><ROUND>；<TEXT> "
    "<HEX>/<HEX>；<TEXT>；<TEXT> <HEX>；<TEXT> <HEX>；<ID>/<n>；<TEXT>："
    "<GATE>/<GATE>/<GATE> <TEXT><ID><TEXT><ROUND>/<ROUND>/<ROUND> <TEXT>，"
    "<TEXT> <VERDICT>/<TEXT>=<n>，<TEXT>=<TEXT>；<ID>；<ID>）",
    "✅ 完成（<ROUND> <TEXT> + <ROUND>/<ROUND>/<ROUND> <TEXT> + "
    "<ROUND>/<ROUND> <TEXT> <GATE>/<GATE>；<TEXT> <n> <TEXT>；<ID> <TEXT>；"
    "已提交 <HEX>（<ID> <GATE>）；<ID>/<n>）",
    "✅ <ROUND>/<ROUND> <TEXT>（<TEXT> <VERDICT>/<n>；<TEXT> "
    "<FINDING>/<FINDING>/<FINDING>）",
    "✅ <ROUND>–<ROUND> <TEXT>（<TEXT> <VERDICT>/<n>；<ROUND>/<ROUND> "
    "<TEXT> <GATE>/<GATE>）",
    "✅ 完成（<ROUND> <VERDICT>/<n>；<GATE> <TEXT>；<n> <TEXT>；<ID>；"
    "<TEXT> <HEX>）",
    "✅ 完成（<DATE>：<TEXT> <HEX>；<ID> <ROUND>/<ID> <ROUND>/<ID> <ROUND> "
    "<TEXT> <VERDICT>/<n>；<ID> <ROUND> <TEXT> <GATE>、<ID> <ROUND> <TEXT> "
    "<GATE>（<n> <TEXT>）；<ID>/<n>/<n>；<ID>/<n>；已提交 <HEX>/<HEX>；"
    "<DATE> <TEXT>（<ID>），<ID> <TEXT>）",
    "✅ <ROUND> <VERDICT>→<ROUND> <VERDICT>/<n>→<ROUND>/<ROUND>/<ROUND>/"
    "<ROUND>/<ROUND> <VERDICT>/<n>；<ROUND> <TEXT> <HEX>，<FINDING><TEXT>"
    "<FINDING>/<FINDING> <TEXT>；<GATE>/<GATE> <TEXT>（<ROUND>→<GATE>、"
    "<ROUND>→<GATE>）",
    "✅ <ROUND>/<ROUND>/<ROUND>/<ROUND>/<ROUND> <TEXT> <VERDICT>/<n>；"
    "<ROUND>（<HEX>）<TEXT> <n> <TEXT>，<ID> <TEXT> <ROUND>/<ROUND>/<ROUND> "
    "<TEXT>；<ID> <TEXT> <ID> <TEXT>；<TEXT>",
    "✅ <ROUND> <VERDICT>→<ROUND>/<ROUND> <VERDICT>/<n>→<ROUND> BLOCKED"
    "（<FINDING><TEXT><ROUND>）→<ROUND>/<ROUND> <VERDICT>/<n>；<ROUND> "
    "<TEXT> <n> <TEXT> <HEX> <TEXT> <GATE>；<ROUND>/<ROUND> <TEXT>",
    "<TEXT> ✅ 完成（<TEXT> <DATE> <TEXT>；<ID>）",
    "✅ 完成",
    "<TEXT> ✅ committed（<ID>；<TEXT> <DATE> <TEXT> <FINDING> <TEXT>）",
    "✅ committed（<DATE> <TEXT>：<TEXT> <HEX> / <TEXT> <HEX>；<ROUND> <TEXT> "
    "BLOCKED <TEXT> <ROUND> <TEXT> <VERDICT>/<n>（<TEXT> <HEX>），<ROUND> "
    "<TEXT>/<ROUND> <TEXT> <VERDICT>/<n>；<FINDING>/<FINDING> <TEXT> <ID> "
    "<TEXT>；<n> <TEXT><n> <TEXT>、<TEXT>（<ID>/<n>/<n>），<ID> <TEXT>；<TEXT>）",
    "✅ committed（<DATE>；<TEXT> <HEX>（<n> <TEXT>）+ <HEX>（<n> <TEXT>）+ "
    "<HEX>（<n> <TEXT>）；<TEXT>；<ROUND>/<ROUND>/<ROUND>/<ROUND>/<ROUND>/"
    "<ROUND>/<ROUND> <TEXT> <VERDICT>/<n>（<ROUND> <TEXT> <ROUND> <TEXT>，"
    "<ID> <TEXT>）；<TEXT> <HEX>/<TEXT> <HEX>/<TEXT> <HEX>/<TEXT> <HEX>/"
    "<TEXT> <HEX>，<TEXT> <DATE> <TEXT>；<TEXT> <FINDING>/<FINDING> <TEXT> "
    "<FINDING> <TEXT>；<TEXT> <FINDING> <TEXT> <ID>；<TEXT> <n> <TEXT> + "
    "<TEXT> <n> <TEXT>（<n> <TEXT>）；<n> <TEXT><n> <TEXT> <DATE> <TEXT>"
    "（<ID>），<TEXT> <ID> <TEXT>，<ID> <TEXT>；<TEXT>）",
    "✅ committed（<DATE>；<TEXT> <HEX>（<n> <TEXT>，<TEXT> <HEX>）；<ROUND> "
    "<VERDICT>→<ROUND>/<ROUND> <VERDICT>/<n>；<GATE> <TEXT>；<TEXT> <n> "
    "<TEXT> + <TEXT> <n> <TEXT>（<n> <TEXT>）；<ID>/<n>；<ID>；<TEXT>）",
    "✅ committed（<DATE>；<TEXT> <HEX>（<n> <TEXT>，<n>+/<n>−，<TEXT> "
    "<HEX>）；<TEXT>/<TEXT> <ROUND>–<ROUND> <TEXT> <VERDICT>/<n>；<TEXT> "
    "<GATE> <ROUND> <VERDICT>→<ROUND>/<ROUND> <VERDICT>/<n>；<TEXT>，<TEXT> "
    "<HEX>，<n> <TEXT>/<n> <TEXT>/<n> <TEXT>；<ID>；<ID>；<ID> <TEXT>；<TEXT>）",
    "🚧 <TEXT>（<DATE> <TEXT>；<TEXT> 已提交 <HEX>（<n> <TEXT>，<TEXT> "
    "<HEX>）；<TEXT>；<TEXT> <ROUND> <VERDICT>→<ROUND>/<ROUND>/<ROUND>/"
    "<ROUND> <VERDICT>/<n>，<ROUND> <TEXT>；**<GATE> <TEXT>（<TEXT> <GATE> "
    "<TEXT>）<TEXT>，<TEXT>，<DATE> <TEXT>**；<TEXT>进行中）",
]


def _frozen_expected(cell):
    """The expectation from the frozen list's categories (leading-first, v2).

    Rule ② decides by the cell's leading marker (or leading chain word-form):
    the leading token records the row's CURRENT state, a ✅ later in the
    narrative marks a milestone and never overrides it. Only a cell whose
    leading character is neither a status marker nor a status word-form falls
    through to the contains-✅ rule (e.g. 「🔧 ✅ 完成（…）」).
    """
    stripped = cell.strip()
    leading = {
        "✅": "completed", "⛔": "blocked", "🔄": "dev",
        "⏳": "triaged", "📋": "triaged", "🚧": "dev",
        "🔴": "blocked", "🛑": "blocked", "⏸": "blocked",
    }
    if stripped[:1] in leading:
        return leading[stripped[:1]]
    for word, state in (
            ("BLOCKED", "blocked"), ("进行中", "dev"), ("已提交", "committed"),
            ("committed", "committed"), ("approved", "approved"),
            ("已审查", "approved"), ("review", "review"),
            ("待审查", "review"), ("审查中", "review"),
            ("triaged", "triaged")):
        if stripped.startswith(word):
            return state
    if "✅" in cell:
        return "completed"
    raise AssertionError("unclassified frozen form: {0!r}".format(cell))


COMPOUND_CELL = ("🔄 M-0 ✅ (2026-09-19)——双半面产出 + R0 定向复审通过；"
                 "批 1 启动")
# DE-IDENTIFIED SHAPE SAMPLE (CR1-02): only the cell's shape is kept — a
# leading 🚧, the parenthesised narrative structure and punctuation; every
# round / count / gate / stage / role / action token is a placeholder. The
# reading depends only on the leading 🚧 (rule ②).
DESCLOSE_FORM2 = (
    "🚧 状态说明（<DEC> <ACTION-1>；<R-1> <STAGE> APPROVED_WITH_NOTES/<n>；"
    "<R-2> <STAGE> NEEDS_CHANGE：<n> 项（<SCOPE-A>、<SCOPE-B>）"
    "+<n> 项；<ROLE> <ACTION-2>；<ACTION-3>，<R-3> <STAGE> / <R-4> <STAGE> "
    "<ACTION-4> G<n>/G<n>）")
# CONSTRUCTED shape sample built on the de-identified form above: two
# BLOCKED occurrences (an active marker and a chain word in one cell), with
# round / count placeholders only. The reading still depends on the leading 🚧.
DESCLOSE_CONSTRUCTED = DESCLOSE_FORM2.replace(
    "<ACTION-2>",
    "<R-5> BLOCKED <ACTION-5>；Check <n> BLOCKED；<ACTION-2>")


def _constructed():
    """The constructed classes: frozen list section four plus v2 additions."""
    return [
        ("⏳ pending", "triaged"),
        ("📋 queued", "triaged"),
        ("🚧 in_progress", "dev"),
        ("🔴 blocked", "blocked"),
        ("🛑 stopped", "blocked"),
        ("⏸ paused", "blocked"),
        ("✅ committed〔{0}〕".format(ANCHOR), "committed"),
        ("committed〔{0}〕".format(ANCHOR), "committed"),
        ("✅ committed", "completed"),
        ("committed", "committed"),
        (COMPOUND_CELL, "dev"),                                     # 复合格
        (DESCLOSE_FORM2, "dev"),                                    # 脱敏形态样例
        (DESCLOSE_CONSTRUCTED, "dev"),                              # 带 BLOCKED 的构造样例
        ("审查中（✅ 代码完成）", "review"),                          # 格首词形
        # REL-108 S25 additions: the four classes the two completion
        # families judge differently (design §4). States are the ONE
        # reader's verdict; only list entries were added (no assertion
        # changed).
        ("已终止", None),
        ("✅ 已完成但测试未完成", "completed"),
        ("完成（待审查）", "review"),
        ("⏳ ✅ committed", "triaged"),
        # R2 Q12: the design table names this cell; measured state triaged.
        ("⏳ 部分已完成", "triaged"),
    ]


def _cell_has_anchor(cell):
    return bool(tp._WRITER_OP_ANCHOR_RE.search(cell))


def _row(cell, task="FIX-9200"):
    return ("| **P1** | {0} | fixture | — | 0.102.1 | deliver | {1} |"
            .format(task, cell))


class FrozenCellGuard(unittest.TestCase):
    """One frozen list, judged cell by cell on both entry points."""

    def _all_cells(self):
        return (REPO_FORMS + CONSUMER_FORMS
                + [cell for cell, _state in _constructed()])

    def test_writer_entry_and_reader_agree_on_every_frozen_cell(self):
        for cell in REPO_FORMS:
            with self.subTest(cell=cell[:40]):
                self.assertEqual(_frozen_expected(cell),
                                 tp.read_task_state(cell))
                self.assertEqual(tp.read_task_state(cell),
                                 tru.detect_row_state(_row(cell)))
        for cell in CONSUMER_FORMS:
            with self.subTest(cell=cell[:40]):
                self.assertEqual(_frozen_expected(cell),
                                 tp.read_task_state(cell))
                self.assertEqual(tp.read_task_state(cell),
                                 tru.detect_row_state(_row(cell)))
        for cell, state in _constructed():
            with self.subTest(cell=cell[:40]):
                self.assertEqual(state, tp.read_task_state(cell))
                self.assertEqual(state, tru.detect_row_state(_row(cell)))

    def test_completion_predicate_is_completed_or_rule_one(self):
        """Reading-side completion is 「read == completed, or rule ①」 (v2).

        A leading non-✅ marker/word with a narrative ✅ is IN FLIGHT: the
        leading token is the row's current state, the ✅ is a milestone.
        """
        for cell in self._all_cells():
            state = tp.read_task_state(cell)
            expected = (state == "completed"
                        or (state == "committed" and _cell_has_anchor(cell)))
            self.assertEqual(expected, tp._status_is_completed(cell), cell)
        self.assertFalse(tp._status_is_completed(COMPOUND_CELL))
        self.assertEqual("dev", tp.read_task_state(COMPOUND_CELL))
        self.assertFalse(tp._status_is_completed(DESCLOSE_CONSTRUCTED))

    def test_span_alone_reads_the_same_state(self):
        """DR23-05: for every frozen cell the span decides the same state."""
        for cell in self._all_cells():
            state, span = tp.read_task_state_with_span(cell)
            self.assertEqual(state, tp.read_task_state(cell), cell)
            if state is None:
                self.assertIsNone(span, cell)
                continue
            self.assertIsNotNone(span, cell)
            self.assertTrue(0 <= span[0] < span[1] <= len(cell), cell)
            self.assertEqual(state, tp.read_task_state(cell[span[0]:span[1]]),
                             cell)

    def test_status_marker_tables_and_derivations(self):
        """Fence three: one marker table, the six derived items in order.

        ``_NON_CANDIDATE_MARKERS`` and ``_STATUS_CELL_MARKERS`` are outside
        the merge; 🔄 must never enter the non-candidate set.
        """
        self.assertEqual(
            tuple(tp._STATUS_MARKER_STATES),
            (("✅", "completed"), ("⛔", "blocked"), ("🔄", "dev"),
             ("⏳", "triaged"), ("📋", "triaged"), ("🚧", "dev"),
             ("🔴", "blocked"), ("🛑", "blocked"), ("⏸", "blocked")))
        self.assertEqual(
            tuple(tp._ACTIVE_MARKER_STATES),
            (("⏳", "triaged"), ("📋", "triaged"), ("🚧", "dev"),
             ("🔴", "blocked"), ("🛑", "blocked"), ("⏸", "blocked")))
        self.assertNotIn("🔄", tp._NON_CANDIDATE_MARKERS)
        self.assertEqual(
            frozenset(m for m, _s in tp._STATUS_MARKER_STATES) - {"🔄"},
            frozenset(tp._STATUS_CELL_MARKERS))

    def test_chain_definition_exists_exactly_two_places(self):
        """Fence nine: the ONE scan lives in test_fix393; delegate to it."""
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import test_fix393_writer_terminal_states as fix393
        fix393.TestWriterContractAuthority(
            "test_chain_definition_lives_in_exactly_two_places"
        ).test_chain_definition_lives_in_exactly_two_places()

    def test_public_name_points_at_the_single_chain(self):
        import workflow_context_bindings as wcb
        self.assertIs(tp._WRITER_STATE_MARKER_CHAIN,
                      wcb._WRITER_STATE_MARKER_CHAIN)

    def test_unanchored_committed_is_not_completion(self):
        self.assertFalse(tp._status_is_completed("committed"))
        self.assertFalse(tp._status_is_completed(
            "committed 已 lock 待派发 (2026-09-23)"))
        self.assertFalse(tp._status_is_completed(
            "已提交 (2026-09-26)"))

    def test_e38_cells_read_completed_not_the_afterword_state(self):
        review_looking = "✅ <TEXT>（<TEXT>，待审查）"
        blocked_looking = ("✅ <ROUND> <VERDICT>→<ROUND>/<ROUND> <VERDICT>/<n>→"
                           "<ROUND> BLOCKED（<FINDING><TEXT><ROUND>）→<ROUND>/"
                           "<ROUND> <VERDICT>/<n>")
        self.assertEqual("completed", tp.read_task_state(review_looking))
        self.assertEqual("completed", tp.read_task_state(blocked_looking))
        self.assertEqual("completed", tru.detect_row_state(_row(review_looking)))
        self.assertEqual("completed", tru.detect_row_state(_row(blocked_looking)))

    def test_anchored_checkmark_committed_is_committed(self):
        self.assertEqual("committed",
                         tp.read_task_state("✅ committed〔{0}〕".format(ANCHOR)))
        self.assertEqual("completed", tp.read_task_state("✅ committed"))

    def test_no_marker_cell_is_unknown(self):
        for cell in ("", "待定", "hand-written narrative"):
            self.assertIsNone(tp.read_task_state(cell), cell)
            self.assertIsNone(tru.detect_row_state(_row(cell)), cell)

    def test_plan_status_anchored_judgment_equals_task_priority(self):
        for cell in self._all_cells():
            self.assertEqual(tp._status_is_writer_committed(cell),
                             plan_status._status_is_writer_committed_cell(cell),
                             cell)

    def test_anchored_completion_is_rule_one_only(self):
        for cell in self._all_cells():
            expected = (tp.read_task_state(cell) == "committed"
                        and _cell_has_anchor(cell))
            self.assertEqual(expected, tp._status_is_writer_committed(cell),
                             cell)


HEADER_7 = "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |"
SEPARATOR = "| --- | --- | --- | --- | --- | --- | --- |"
ID_FIRST_HEADER = (
    "| ID | 阶段 | 任务项 | 依赖 | 目标版本 | 输出 | Owner (DRI) | 协同角色 | "
    "Escalation | 状态 | 优先级 | 计划开始 | 计划完成 | 实际完成 | Gate | "
    "验收标准 | 证据 | 风险/偏差 | 纠偏动作 | 备注 |")
ID_FIRST_ROW = (
    "| FIX-9310 | 开发实现 | 旧形态行 | — | 0.54.0 | 模块代码 | dev | — | — | "
    "🔄 进行中 | P1 | 2026-01-01 | 2026-01-05 |  | G5 | 验收通过 | — | 无 | 无 | 备注 |")


class _TempTracker(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.tracker = self.gov / "plan-tracker.md"
        self.ledger = self.gov / "plan-tracker.md.ops.jsonl"

    def start(self, unit):
        loop_workflow.start(
            self.root, unit_id=unit, goal="Anchor facts",
            acceptance="Rows total seven", tier="inner", gate=None,
            check_command=[sys.executable, "-c", "print(3+4)"],
            expect_output="7")

    def write(self, *rows):
        self.tracker.write_text("\n".join([HEADER_7, SEPARATOR] + list(rows))
                                + "\n", encoding="utf-8")

    def receipts(self):
        return tru._read_receipts(self.ledger)


class RowExitRemedyTests(_TempTracker):
    def test_unmarked_row_update_still_refused_and_points_at_anchor(self):
        row = _row("待定", "FIX-9300")
        self.write(row)
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9300", from_state="dev",
            to_state="review", reason="hand-written row", ledger=self.ledger)
        self.assertEqual("schema_violation", result.code)
        self.assertIn("--anchor", result.detail)
        self.assertEqual(row + "\n", self._body())

    def _body(self):
        return self.tracker.read_text(encoding="utf-8").split(SEPARATOR + "\n")[-1]


class AnchorTests(_TempTracker):
    def test_anchor_declares_state_and_keeps_every_other_cell(self):
        row = _row("待定", "FIX-9301")
        self.write(row)
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9301", state="dev",
            basis="存量手写行补锚", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self._body()
        before_cells = row.split("|")
        after_cells = after.split("|")
        self.assertEqual(len(before_cells), len(after_cells))
        for index in range(len(before_cells) - 1):
            if index == len(before_cells) - 2:
                continue  # the status cell is the one that changed
            self.assertEqual(before_cells[index], after_cells[index])
        self.assertEqual("🔄 进行中 〔" + ANCHOR + "〕",
                         after_cells[-2].strip())
        (receipt,) = self.receipts()
        self.assertEqual("handwritten", receipt["declared_from"])
        self.assertEqual("存量手写行补锚", receipt["basis"])
        self.assertEqual("anchor", receipt["action"])

    def test_anchor_refuses_checkmark_cell(self):
        self.write(_row("✅ <TEXT>（<TEXT>，待审查）", "FIX-9302"))
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9302", state="completed",
            basis="不该走到这里", ledger=self.ledger)
        self.assertEqual("schema_violation", result.code)
        self.assertIn("--anchor", result.detail)
        self.assertNotIn("〔" + ANCHOR + "〕", self._body())

    def test_anchor_refuses_active_marker_cell(self):
        self.write(_row("⏳ 待执行", "FIX-9303"))
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9303", state="triaged",
            basis="不该走到这里", ledger=self.ledger)
        self.assertEqual("schema_violation", result.code)

    def test_b_class_keeps_the_written_word_and_only_adds_the_anchor(self):
        cell = "committed 已 lock 待派发 (2026-09-23)"
        self.write(_row(cell, "FIX-9304"))
        self.start("FIX-9304")
        loop_workflow.verify_command(self.root, "FIX-9304")
        refused = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9304", state="dev",
            basis="b 类只补锚", ledger=self.ledger, project_root=self.root)
        self.assertEqual("schema_violation", refused.code)
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9304", state=None,
            basis="b 类只补锚", operation_id=ANCHOR, ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertEqual(cell + " 〔" + ANCHOR + "〕", self._status_text())

    def _status_text(self):
        return self._body().split("|")[-2].strip()

    def _body(self):
        return self.tracker.read_text(encoding="utf-8").split(SEPARATOR + "\n")[-1]


class AnchorMachineFactsTests(_TempTracker):
    def test_incomplete_unit_refuses_completed_and_committed(self):
        self.write(_row("待定", "FIX-9320"))
        self.start("FIX-9320")
        for state in ("completed", "committed"):
            result = tru.execute_anchor(
                target=self.tracker, task_id="FIX-9320", state=state,
                basis="声明完成", ledger=self.ledger, project_root=self.root)
            self.assertEqual("cross_record_violation", result.code, state)
            self.assertIn("S9b", result.detail)

    def test_all_units_completed_admits_committed_declaration(self):
        self.write(_row("待定", "FIX-9321"))
        self.start("FIX-9321")
        loop_workflow.verify_command(self.root, "FIX-9321")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9321", state="committed",
            basis="单元全部完成", operation_id=ANCHOR, ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        from change_triage import completed_task_ids
        done = completed_task_ids(
            self.tracker.read_text(encoding="utf-8"), self.gov)
        self.assertIn("FIX-9321", done)

    def test_declared_non_terminal_state_needs_no_unit_facts(self):
        self.write(_row("待定", "FIX-9322"))
        self.start("FIX-9322")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9322", state="dev",
            basis="声明为开发中", operation_id=ANCHOR, ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)


class WriterRowShapeTests(_TempTracker):
    def test_e37_class_checkmark_rows_flip_without_anchor(self):
        """A hand-written ✅ row (no anchor) reads completed and updates
        through --to; the splice replaces the ✅ token that decided it."""
        for cell in ("✅ 已验收（REVIEW-AUDIT-169-R1；Codex 4/4）",
                     "✅ <TEXT>（<TEXT>，待审查）"):
            candidate = tru.build_candidate_row(
                _row(cell, "FIX-9331"), from_state="completed",
                to_state="committed", operation_id=ANCHOR)
            self.assertEqual("committed", tru.detect_row_state(candidate),
                             cell)
            self.assertIn("✅ committed", candidate)

    def test_active_marker_row_flips_without_anchor(self):
        candidate = tru.build_candidate_row(
            _row("⏳ 待执行", "FIX-9332"), from_state="triaged",
            to_state="dev", operation_id=ANCHOR)
        self.assertEqual("dev", tru.detect_row_state(candidate))

    def test_writer_product_needs_no_anchor(self):
        row = ("| **P1** | FIX-9330 | fixture | — | 0.102.1 | deliver | "
               "🔄 进行中〔" + ANCHOR + "〕 |")
        self.write(row)
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9330", from_state="dev",
            to_state="review", reason="writer product", ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)

    def test_id_first_legacy_row_is_located_read_and_flipped_in_place(self):
        text = "\n".join(["# 0.54 期 ID 首列表", ID_FIRST_HEADER,
                          "| " + " | ".join(["---"] * 20) + " |",
                          ID_FIRST_ROW]) + "\n"
        self.tracker.write_text(text, encoding="utf-8")
        parsed = {task.task_id: task for task in tp.parse_task_dependencies(text)}
        self.assertIn("FIX-9310", parsed)
        self.assertEqual("dev", tp.read_task_state(parsed["FIX-9310"].status))
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9310", from_state="dev",
            to_state="review", reason="old shape", ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self.tracker.read_text(encoding="utf-8").splitlines()
        original_cells = ID_FIRST_ROW.split("|")
        after_cells = after[-1].split("|")
        self.assertEqual(len(original_cells), len(after_cells))
        self.assertEqual(original_cells[1:10], after_cells[1:10])
        self.assertEqual(original_cells[11:], after_cells[11:])
        self.assertIn("review", after_cells[10])
        self.assertIn("〔", after_cells[10])


class StatusColumnTests(_TempTracker):
    def test_empty_declared_status_cell_reads_none_and_anchor_writes_it_only(self):
        """(14) / CR0-01: empty status cell + a neighbor carrying a word-form.

        The declared 状态 column is empty; the 验收要求 neighbor says
        「review 通过」. Reading must be None (never the neighbor), and
        --anchor must write the declared column, leaving the neighbor
        byte-identical.
        """
        row = "| **P1** | FIX-9400 | x | — | 0.102.1 | 验收 review 通过 |  |"
        self.write(row)
        # The table-context read is the declared (empty) status column — not
        # the neighbour; the bare no-table default is the last non-empty cell
        # (22), so the table context is what must be asserted here.
        _idx, located, column = tru._locate_row_with_column(
            self.tracker.read_text(encoding="utf-8"), "FIX-9400")
        self.assertEqual(6, column)
        self.assertIsNone(tru.detect_row_state(located, status_column=column))
        self.assertEqual(
            row + "\n",
            self.tracker.read_text(encoding="utf-8").split(
                SEPARATOR + "\n")[-1])
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9400", state="dev",
            basis="空状态格补锚", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self.tracker.read_text(encoding="utf-8").split(
            SEPARATOR + "\n")[-1]
        before_cells, after_cells = row.split("|"), after.split("|")
        self.assertEqual(len(before_cells), len(after_cells))
        self.assertEqual(before_cells[6], after_cells[6])  # 验收要求邻格
        self.assertEqual("🔄 进行中 〔" + ANCHOR + "〕",
                         after_cells[7].strip())
        self.assertEqual("dev", tru.detect_row_state(after.rstrip("\n")))

    def test_first_column_id_row_outside_a_task_table_is_not_located(self):
        """(15): the ID-first shape anchors only inside a recognized table."""
        text = ("# prose\n\n| FIX-9500 | 阶段 | x | — | 0.102.1 | d | "
                "🔄 进行中 |\n")
        with self.assertRaisesRegex(ValueError, "no task row anchored"):
            tru.locate_task_row(text, "FIX-9500")


class NoTrailingPipeTests(_TempTracker):
    """(21) CR1-01: the last `|` is a cell boundary, not a suffix marker."""

    def test_split_keeps_last_cell_when_no_trailing_pipe(self):
        prefix, cells, suffix, trailing = tp.split_row_raw("| a | b")
        self.assertEqual("", prefix)
        self.assertEqual([" a ", " b"], cells)
        self.assertEqual("", suffix)
        self.assertFalse(trailing)

    def test_whitespace_after_last_pipe_stays_the_suffix(self):
        prefix, cells, suffix, trailing = tp.split_row_raw("| a | b |   ")
        self.assertEqual([" a ", " b "], cells)
        self.assertEqual("   ", suffix)
        self.assertTrue(trailing)

    def test_no_trailing_pipe_row_reads_true_state(self):
        row = "| **P1** | FIX-9560 | x | — | 0.102.1 | deliver | ✅ 完成"
        self.write(row)
        _idx, located, column = tru._locate_row_with_column(
            self.tracker.read_text(encoding="utf-8"), "FIX-9560")
        self.assertEqual(6, column)
        self.assertEqual("completed",
                         tru.detect_row_state(located, status_column=column))

    def test_no_trailing_pipe_anchor_writes_last_cell_and_keeps_no_pipe(self):
        row = "| **P1** | FIX-9561 | x | — | 0.102.1 | deliver | 待定"
        self.write(row)
        before_cells = tp.split_row_raw(row)[1]
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9561", state="dev",
            basis="无尾管道补锚", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self.tracker.read_text(encoding="utf-8").split(
            SEPARATOR + "\n")[-1].rstrip("\n")
        self.assertFalse(after.endswith("|"), after)
        after_cells = tp.split_row_raw(after)[1]
        self.assertEqual(7, len(after_cells))
        self.assertEqual(before_cells[:6], after_cells[:6])
        self.assertEqual("🔄 进行中 〔" + ANCHOR + "〕",
                         after_cells[6].strip())

    def test_parse_source_reads_the_last_cell_of_a_no_trailing_pipe_row(self):
        """CR2-03: the parse source itself sees the last cell as the status."""
        row = "| **P1** | FIX-9562 | x | — | 0.102.1 | deliver | ✅ 完成"
        text = "### 最近完成（本会话提交窗口）\n" + row + "\n"
        rows = list(tp._iter_task_table_rows(text))
        self.assertEqual(1, len(rows))
        _index, cells, _col_index, _width = rows[0]
        self.assertEqual(7, len(cells))
        self.assertEqual("✅ 完成", cells[-1])
        parsed = {t.task_id: t for t in tp.parse_task_dependencies(text)}
        self.assertEqual("✅ 完成", parsed["FIX-9562"].status)

    def test_flip_rejoin_keeps_no_trailing_pipe(self):
        """CR2-03: the flip path's rejoin preserves the no-pipe shape."""
        row = "| **P1** | FIX-9563 | x | — | 0.102.1 | deliver | 🔄 进行中"
        before = tp.split_row_raw(row)[1]
        candidate = tru.build_candidate_row(
            row, from_state="dev", to_state="review", operation_id=ANCHOR)
        self.assertFalse(candidate.endswith("|"), candidate)
        parts = tp.split_row_raw(candidate)
        self.assertFalse(parts[3])
        after = parts[1]
        self.assertEqual(7, len(after))
        self.assertEqual(before[:6], after[:6])
        self.assertIn("review", after[6])
        self.assertIn("〔" + ANCHOR + "〕", after[6])

    def test_suffix_refresh_rejoin_keeps_no_trailing_pipe(self):
        """CR2-03: the suffix-alignment path's rejoin preserves the shape."""
        cell = "✅ committed 审查中 (2026-09-25) 〔" + ANCHOR + "〕"
        row = "| **P1** | FIX-9564 | x | — | 0.102.1 | deliver | " + cell
        before = tp.split_row_raw(row)[1]
        candidate = tru.refresh_candidate_row(row, operation_id=ANCHOR)
        self.assertFalse(candidate.endswith("|"), candidate)
        parts = tp.split_row_raw(candidate)
        self.assertFalse(parts[3])
        after = parts[1]
        self.assertEqual(7, len(after))
        self.assertEqual(before[:6], after[:6])
        self.assertNotIn("审查中", after[6])
        self.assertIn("committed", after[6])
        self.assertIn("〔" + ANCHOR + "〕", after[6])


class UndeclaredStatusColumnTests(_TempTracker):
    """CR1-03/05/06: no declared column → write only into the last cell."""

    def _bare(self, row):
        self.tracker.write_text(row + "\n", encoding="utf-8")

    def test_headerless_empty_last_cell_refuses_write_with_two_ways_out(self):
        """(19): trailing pipe + empty last cell: read unchanged, write refused."""
        row = "| **P1** | FIX-9570 | x | — | 0.102.1 | deliver |  |"
        self._bare(row)
        self.assertIsNone(tru.detect_row_state(row))  # last non-empty: deliver
        before = self.tracker.read_bytes()
        for call in (
            lambda: tru.execute_anchor(
                target=self.tracker, task_id="FIX-9570", state="dev",
                basis="b", operation_id=ANCHOR, ledger=self.ledger),
            lambda: tru.execute_update(
                target=self.tracker, task_id="FIX-9570", from_state="dev",
                to_state="review", reason="r", operation_id=ANCHOR,
                ledger=self.ledger),
        ):
            result = call()
            self.assertEqual("cross_record_violation", result.code,
                             result.detail)
            self.assertIn(
                "re-run task-row-update --task FIX-9570 --anchor", result.detail)
            self.assertIn("re-run with --to", result.detail)
            self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())

    def test_header_without_status_column_refusal_names_the_cause(self):
        """DR23-R3-03: a header without 状态 uses the declarative text."""
        header = "| 优先级 | ID | 事项 | 需求来源 | 版本 | 验收要求 |"
        row = "| **P1** | FIX-9811 | x | — | 0.102.1 | deliver |  |"
        self.tracker.write_text(
            "\n".join([header, SEPARATOR, row]) + "\n", encoding="utf-8")
        text = self.tracker.read_text(encoding="utf-8")
        layout = tp.task_row_layout(text)[2]
        self.assertEqual(5, layout["status"])
        self.assertFalse(layout["declared"])
        self.assertIsNone(layout["declared_status"])
        before = self.tracker.read_bytes()
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9811", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("cross_record_violation", result.code, result.detail)
        self.assertTrue(
            result.detail.startswith(
                "this row's table declares no status column"), result.detail)
        self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())

    def test_headerless_nonempty_last_cell_reads_and_writes_normally(self):
        """(20): a non-empty last cell is locatable and writable."""
        row = "| **P1** | FIX-9571 | x | — | 0.102.1 | deliver | 🔄 进行中 |"
        self._bare(row)
        _idx, located, column = tru._locate_row_with_column(
            self.tracker.read_text(encoding="utf-8"), "FIX-9571")
        self.assertEqual(6, column)
        self.assertEqual("dev", tru.detect_row_state(located,
                                                     status_column=column))
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9571", from_state="dev",
            to_state="review", reason="r", operation_id=ANCHOR,
            ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        self.assertIn("review 〔" + ANCHOR + "〕",
                      self.tracker.read_text(encoding="utf-8"))

    def test_headerless_unmarked_last_cell_anchors_in_place(self):
        row = "| **P1** | FIX-9572 | x | — | 0.102.1 | deliver | 待定 |"
        self._bare(row)
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9572", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self.tracker.read_text(encoding="utf-8").splitlines()[-1]
        self.assertIn("🔄 进行中 〔" + ANCHOR + "〕", after)

    def test_width_mismatch_refusal_names_its_own_cause(self):
        """CR2-01 (a): 8 cells vs a 7-column header, status at index 6."""
        row = ("| **P1** | FIX-9573 | x | — | 0.102.1 | deliver | triaged |  |")
        self.write(row)
        self.assertEqual("triaged", tru.detect_row_state(row))
        before = self.tracker.read_bytes()
        for call in (
            lambda: tru.execute_anchor(
                target=self.tracker, task_id="FIX-9573", state="dev",
                basis="b", operation_id=ANCHOR, ledger=self.ledger),
            lambda: tru.execute_update(
                target=self.tracker, task_id="FIX-9573", from_state="dev",
                to_state="review", reason="r", operation_id=ANCHOR,
                ledger=self.ledger),
        ):
            result = call()
            self.assertEqual("cross_record_violation", result.code,
                             result.detail)
            self.assertTrue(
                result.detail.startswith(
                    "this row has 8 cells and so does not match its table "
                    "header"), result.detail)
            self.assertIn(
                "do not write the status marker into the trailing empty "
                "cell by hand", result.detail)
            self.assertFalse(
                result.detail.startswith(
                    "this row's table declares no status column"),
                result.detail)
            self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())

    def test_width_mismatch_refusal_for_an_unmarked_cell(self):
        """CR2-01 (b): the same shape with 「待定」 at the declared index."""
        row = ("| **P1** | FIX-9574 | x | — | 0.102.1 | deliver | 待定 |  |")
        self.write(row)
        before = self.tracker.read_bytes()
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9574", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("cross_record_violation", result.code, result.detail)
        self.assertTrue(
            result.detail.startswith(
                "this row has 8 cells and so does not match its table "
                "header"), result.detail)
        self.assertFalse(
            result.detail.startswith(
                "this row's table declares no status column"),
            result.detail)
        self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())
        update = tru.execute_update(
            target=self.tracker, task_id="FIX-9574", from_state="dev",
            to_state="review", reason="r", operation_id=ANCHOR,
            ledger=self.ledger)
        self.assertEqual("cross_record_violation", update.code,
                         update.detail)
        self.assertTrue(
            update.detail.startswith(
                "this row has 8 cells and so does not match its table "
                "header"), update.detail)
        self.assertFalse(
            update.detail.startswith(
                "this row's table declares no status column"), update.detail)
        self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())

    def test_unescaped_middle_pipe_with_true_status_last_cell_still_writes(self):
        """CR2-01 (c): the located cell is the last one — normal write."""
        row = ("| **P1** | FIX-9575 | x | 说明 | 更多 | 0.102.1 | deliver | "
               "待定 |")
        self.write(row)
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9575", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        after = self.tracker.read_text(encoding="utf-8").splitlines()[-1]
        self.assertIn("🔄 进行中 〔" + ANCHOR + "〕", after)

    def test_no_column_read_equals_parse_source_fallback(self):
        """(22) CR2-03: headerless-table rows go through tp._row_status_index."""
        for cell in ("✅ 已完成", "⏳ 待执行", "🔴 阻塞",
                     "✅ <TEXT>（<TEXT>，待审查）"):
            with self.subTest(cell=cell):
                row = _row(cell, "FIX-9580")
                text = "### 最近完成（本会话提交窗口）\n" + row + "\n"
                layout = tp.task_row_layout(text)
                self.assertIn(1, layout)
                info = layout[1]
                self.assertFalse(info["declared"])
                self.assertIsNone(info["declared_status"])
                raw = tp.split_row_raw(row)[1]
                self.assertEqual(tp._row_status_index(raw, {}, 0),
                                 info["status"])
                index, located, column = tru._locate_row_with_column(
                    text, "FIX-9580")
                self.assertEqual(1, index)
                self.assertEqual(info["status"], column)
                self.assertEqual(
                    tp.read_task_state(cell),
                    tru.detect_row_state(located, status_column=column))
                self.assertEqual(tp.read_task_state(cell),
                                 tru.detect_row_state(located))
                parsed = {t.task_id: t
                          for t in tp.parse_task_dependencies(text)}
                self.assertEqual(cell, parsed["FIX-9580"].status)

    def test_no_column_read_equals_parse_fallback_with_trailing_whitespace(self):
        """(22) CR2-03: a line-end-whitespace row keeps the same fallback."""
        cell = "✅ 已完成"
        row = _row(cell, "FIX-9581") + "   "
        text = "### 最近完成（本会话提交窗口）\n" + row + "\n"
        layout = tp.task_row_layout(text)
        self.assertIn(1, layout)
        info = layout[1]
        self.assertFalse(info["declared"])
        self.assertIsNone(info["declared_status"])
        raw = tp.split_row_raw(row)[1]
        self.assertEqual(tp._row_status_index(raw, {}, 0), info["status"])
        _index, located, column = tru._locate_row_with_column(
            text, "FIX-9581")
        self.assertEqual(info["status"], column)
        self.assertEqual("completed",
                         tru.detect_row_state(located, status_column=column))
        parsed = {t.task_id: t for t in tp.parse_task_dependencies(text)}
        self.assertEqual(cell, parsed["FIX-9581"].status)


class LockDisciplineTests(_TempTracker):
    def test_non_terminal_anchor_takes_no_runtime_lock(self):
        self.write(_row("待定", "FIX-9550"))
        self.start("FIX-9550")
        for stale in self.gov.glob("flow-unit-runtime*.lock"):
            stale.unlink()
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9550", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertFalse((self.gov / "flow-unit-runtime.json.lock").exists())

    def test_runtime_lock_precedes_target_lock(self):
        self.write(_row("待定", "FIX-9551"))
        self.start("FIX-9551")
        loop_workflow.verify_command(self.root, "FIX-9551")
        order = []
        real_lock = tru._write_lock

        @contextlib.contextmanager
        def recorder(path, **kwargs):
            order.append(Path(path).name)
            with real_lock(path, **kwargs):
                yield

        with mock.patch.object(tru, "_write_lock", side_effect=recorder):
            result = tru.execute_anchor(
                target=self.tracker, task_id="FIX-9551", state="completed",
                basis="b", operation_id=ANCHOR, ledger=self.ledger,
                project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertEqual(order[:2],
                         ["flow-unit-runtime.json", "plan-tracker.md"])


class ReceiptStatusCellTests(_TempTracker):
    def test_flip_receipt_records_status_cell_before(self):
        self.write(_row("🔄 进行中", "FIX-9510"))
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9510", from_state="dev",
            to_state="review", reason="r", operation_id=ANCHOR,
            ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        self.assertEqual("🔄 进行中", self.receipts()[-1]["status_cell_before"])

    def test_anchor_receipt_records_status_cell_before(self):
        self.write(_row("待定", "FIX-9511"))
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9511", state="dev",
            basis="b", operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        self.assertEqual("待定", self.receipts()[-1]["status_cell_before"])

    def test_refresh_receipt_records_status_cell_before(self):
        cell = "✅ committed 审查中 (2026-09-25) 〔" + ANCHOR + "〕"
        self.write(_row(cell, "FIX-9512"))
        result = tru.execute_refresh(
            target=self.tracker, task_id="FIX-9512", reason="r",
            ledger=self.ledger)
        self.assertEqual("ok", result.code, result.detail)
        receipt = self.receipts()[-1]
        self.assertEqual(cell, receipt["status_cell_before"])


class AnchorRemedyTests(_TempTracker):
    """CR0-02: all three (b)-class refusals name an executable --anchor."""

    def test_b_class_illegal_transition_points_at_anchor(self):
        self.write(_row("committed 已 lock 待派发 (2026-09-23)", "FIX-9520"))
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9520",
            from_state="committed", to_state="dev", reason="r",
            ledger=self.ledger)
        self.assertEqual("illegal_transition", result.code, result.detail)
        self.assertIn("--anchor --basis", result.detail)

    def test_b_class_cas_refusal_points_at_anchor(self):
        self.write(_row("committed 已 lock 待派发 (2026-09-23)", "FIX-9521"))
        result = tru.execute_update(
            target=self.tracker, task_id="FIX-9521", from_state="dev",
            to_state="review", reason="r", ledger=self.ledger)
        self.assertEqual("revision_conflict", result.code, result.detail)
        self.assertIn("--anchor --basis", result.detail)

    def test_refresh_unanchored_points_at_anchor(self):
        self.write(_row("committed 已 lock 待派发 (2026-09-23)", "FIX-9522"))
        result = tru.execute_refresh(
            target=self.tracker, task_id="FIX-9522", reason="r",
            ledger=self.ledger)
        self.assertEqual("schema_violation", result.code, result.detail)
        self.assertIn("--anchor --basis", result.detail)


class ArchiveAnchorFactsTests(_TempTracker):
    """B4 / DR23-03: the archive reader is the no-unit machine fact."""

    def archive_index(self, task_id):
        arch = self.gov / "archive"
        arch.mkdir(parents=True, exist_ok=True)
        (arch / "index.md").write_text(
            "# 归档索引\n\n## Task 索引\n\n"
            "| Task ID | 状态 | 版本 | 归档文件 |\n"
            "| --- | --- | --- | --- |\n"
            "| {0} | 已完成 (2026-11-29) | 0.102.1 | archive/tasks/x.md |\n"
            .format(task_id), encoding="utf-8")

    def test_no_unit_archive_completed_admits_completed(self):
        self.write(_row("待定", "FIX-9530"))
        self.archive_index("FIX-9530")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9530", state="completed",
            basis="归档读取器判完成", operation_id=ANCHOR,
            ledger=self.ledger, project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertIn("✅ 完成 〔", self.tracker.read_text(encoding="utf-8"))

    def test_splice_repair_needs_independent_completion_and_rechecks_withdrawal(self):
        task = "FIX-9531"
        core = "✅ 完成 · BLOCKED"
        self.write(_row(core, task))
        request = dict(target=self.tracker, task_id=task, state="completed",
                       basis="witnessed failed committed edge", operation_id=ANCHOR)
        baseline = self.tracker.read_bytes()
        self.assertEqual("cross_record_violation", tru.execute_anchor(**request).code)
        self.assertEqual(baseline, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())
        self.archive_index(task)
        index = self.gov / "archive/index.md"
        args = ["--anchor", "--state", "completed", "--basis", request["basis"],
                "--task", task, "--file", str(self.tracker), "--operation-id", ANCHOR, "--dry-run"]
        with contextlib.redirect_stdout(io.StringIO()) as saved:
            self.assertEqual(0, tru.main(args))
        dry = json.loads(saved.getvalue())
        rev = dry["observed_revision"]
        index.unlink()
        self.assertEqual("cross_record_violation",
                         tru.execute_anchor(**request, expected_revision=rev).code)
        self.assertEqual(baseline, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())
        self.archive_index("FIX-9539")
        folder = self.gov / "archive/tasks"
        folder.mkdir()
        archive = folder / "tasks-v0.102.1.md"
        archive.write_text("| FIX-9531 | topic | P2 | a | a | a | a | a | a | 已完成 |\n",
                           encoding="utf8")
        self.assertEqual("ok", tru.execute_anchor(**request, expected_revision=rev).code)
        self.assertEqual(core, self.receipts()[0]["status_cell_before"])
        archive.unlink()
        self.assertEqual("ok", tru.execute_anchor(**request, expected_revision=rev).code)
        self.assertEqual(1, len(self.receipts()))

    def test_bad_splice_uses_existing_unit_even_when_archive_agrees(self):
        task = "FIX-9549"
        self.start(task)
        self.archive_index(task)
        self.write(_row("✅ 完成 · ⛔", task))
        request = dict(target=self.tracker, task_id=task, state="completed", basis="signed G6")
        self.assertEqual("cross_record_violation", tru.execute_anchor(**request).code)
        loop_workflow.verify_command(self.root, task)
        self.assertEqual("ok", tru.execute_anchor(**request).code)
        self.assertEqual("ok", tru.execute_update(target=self.tracker, task_id=task,
                         from_state="completed", to_state="committed", reason="normal closure").code)

    def test_no_unit_without_archive_refused_with_executable_s9b(self):
        self.write(_row("待定", "FIX-9531"))
        before = self.tracker.read_bytes()
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9531", state="completed",
            basis="无事实", ledger=self.ledger, project_root=self.root)
        self.assertEqual("cross_record_violation", result.code, result.detail)
        self.assertIn("loop start --unit FIX-9531 --tier inner --goal",
                      result.detail)
        self.assertEqual(before, self.tracker.read_bytes())
        self.assertFalse(self.ledger.exists())

    def test_incomplete_unit_refused_even_when_archive_completed(self):
        self.write(_row("待定", "FIX-9532"))
        self.archive_index("FIX-9532")
        self.start("FIX-9532")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9532", state="completed",
            basis="归档读取器判完成", ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("cross_record_violation", result.code, result.detail)
        self.assertIn("S9b", result.detail)

    def test_b_class_no_unit_archive_completed_passes(self):
        self.write(_row("committed 已 lock 待派发 (2026-09-23)", "FIX-9533"))
        self.archive_index("FIX-9533")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9533", state=None,
            basis="b 类归档事实", operation_id=ANCHOR,
            ledger=self.ledger, project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertIn("committed 已 lock 待派发 (2026-09-23) 〔",
                      self.tracker.read_text(encoding="utf-8"))

    def test_anchor_completed_checks_facts_under_runtime_lock(self):
        """(17): the machine-facts read happens inside the runtime write lock."""
        self.write(_row("待定", "FIX-9534"))
        self.start("FIX-9534")
        loop_workflow.verify_command(self.root, "FIX-9534")
        entered = {"runtime": False}
        real_lock = tru._write_lock

        @contextlib.contextmanager
        def recorder(path, **kwargs):
            if Path(path).name == "flow-unit-runtime.json":
                entered["runtime"] = True
            with real_lock(path, **kwargs):
                yield

        real_require = loop_receipts_mod.require_task_exit

        def guarded(root, task):
            self.assertTrue(entered["runtime"],
                            "facts checked before the runtime lock")
            return real_require(root, task)

        with mock.patch.object(tru, "_write_lock", side_effect=recorder), \
                mock.patch.object(loop_receipts_mod, "require_task_exit",
                                  side_effect=guarded):
            result = tru.execute_anchor(
                target=self.tracker, task_id="FIX-9534", state="completed",
                basis="单元已完成", operation_id=ANCHOR,
                ledger=self.ledger, project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)


class SpliceRegressionTests(_TempTracker):
    def test_to_state_canonical_form_present_only_adds_anchor(self):
        """CR0-07: 「✅ committed（5f89a09）」 must not become committed twice."""
        candidate = tru.build_candidate_row(
            _row("✅ committed（5f89a09）", "FIX-9540"),
            from_state="completed", to_state="committed",
            operation_id=ANCHOR)
        self.assertEqual(1, candidate.count("committed"), candidate)
        self.assertIn("✅ committed（5f89a09） 〔" + ANCHOR + "〕", candidate)

    def test_b_class_state_committed_passes_with_completed_unit(self):
        """(12) library path: --state committed on the (b) class."""
        self.write(_row("committed 已 lock 待派发 (2026-09-23)", "FIX-9541"))
        self.start("FIX-9541")
        loop_workflow.verify_command(self.root, "FIX-9541")
        result = tru.execute_anchor(
            target=self.tracker, task_id="FIX-9541", state="committed",
            basis="b 类只补锚", operation_id=ANCHOR, ledger=self.ledger,
            project_root=self.root)
        self.assertEqual("ok", result.code, result.detail)
        self.assertIn("committed 已 lock 待派发 (2026-09-23) 〔",
                      self.tracker.read_text(encoding="utf-8"))


class ManualInterventionPathTests(_TempTracker):
    """CR1-07 ②③: the two normally-unreachable paths, by substitute input."""

    def test_row_changed_between_location_and_commit_is_manual_intervention(self):
        """②: a stale in-memory row cannot be committed over the re-read one."""
        row = _row("待定", "FIX-9590")
        self.write(row)
        text = self.tracker.read_text(encoding="utf-8")
        row_index = text.split("\n").index(row)
        result, new_revision = tru._commit_row_and_receipt(
            target=self.tracker, text=text, row_index=row_index,
            row_line=row + " (stale)", candidate_row=row, receipt={},
            ledger_path=self.ledger, operation_id=ANCHOR,
            task_id="FIX-9590", expected_state="dev")
        self.assertEqual("manual_intervention", result.code, result.detail)
        self.assertIn("changed between location and commit", result.detail)
        self.assertEqual(0, new_revision)
        self.assertEqual(text, self.tracker.read_text(encoding="utf-8"))
        self.assertFalse(self.ledger.exists())

    def test_refresh_extra_check_index_error_is_manual_intervention(self):
        """③: the post-write extra-check IndexError is a manual refusal."""
        cell = "✅ committed 审查中 (2026-09-25) 〔" + ANCHOR + "〕"
        self.write(_row(cell, "FIX-9591"))
        real = tru.find_stale_progress_phrases
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise IndexError("status cell vanished")
            return real(*args, **kwargs)

        with mock.patch.object(
                tru, "find_stale_progress_phrases", side_effect=flaky):
            result = tru.execute_refresh(
                target=self.tracker, task_id="FIX-9591", reason="r",
                operation_id=ANCHOR, ledger=self.ledger)
        self.assertEqual("manual_intervention", result.code, result.detail)
        self.assertEqual("succeeded", result.execution)
        self.assertIn("refreshed row's status cell vanished", result.detail)


if __name__ == "__main__":
    unittest.main()
