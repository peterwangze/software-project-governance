"""FIX-690 K5 — the task-level review line and its evidence channel.

Design redo-k2.r5 §3.1/§3.3/§3.8: a task without a goal artifact keeps the
review-limit line in evidence rows.  ``evidence-append --type 换路径`` runs
the same field validation as ``goal-bridge --action path-switch``, writes
the machine marker segment, counts consecutive path rows per task (a pass
review round clears them), appends the ``换路径-停放`` row in the SAME
write when the third switch (or the menu) is exhausted, and refuses a
re-registration without a new DEC/EVD afterwards.  The parked-row reader
covers the evidence archives; direct-write rows without the machine
marker are never recognised (V7b's input).

Basis: DEC-592 item (1) (auto path switch, disclose, never ask), DEC-638/
DEC-640 (the line must not become a stop point), design §3.8 and the K5
work order.  Every fixture runs in a temp directory.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import goal_bridge as gb  # noqa: E402
import governance_store as gs  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402

TASK = "FIX-690"
LINE = TASK + ":G6"
GOAL = ("目标对齐：任务级审查线的换路径登记与停放由同一套机器校验把住，"
        "与项目目标（过程自动、到限不停下问用户）一致。")
BASIS = "事实依据：本用例守护任务级审查线的换路径模式与按任务计数"

TRACKER_HEADER = (
    "# Fixture\n\n### 优先级一览\n"
    "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
)


def _evidence_header():
    return ("# 当前项目证据记录\n\n"
            "| id | task | type | description | basis | artifacts | actor "
            "| date | gate | conclusion |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")


class TaskLineTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "evidence-log.md").write_text(
            _evidence_header(), encoding="utf-8")
        self.set_task_state("⏳ 待执行")
        self.decision_log("DEC-950", decider="用户",
                          content="继续 FIX-690 任务级审查线的再登记")

    # ── fixtures ───────────────────────────────────────────────────────
    def set_task_state(self, status_cell):
        (self.gov / "plan-tracker.md").write_text(
            TRACKER_HEADER + "| P0 | {0} | review line | — | 1.0 | {1} |\n"
            .format(TASK, status_cell), encoding="utf-8")

    def decision_log(self, dec_id, *, decider, content):
        (self.gov / "decision-log.md").write_text(
            "# 当前项目决策记录\n\n"
            "| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| {0} | 2026-12-19 | {1} | {2} | 事实依据 |\n".format(
                dec_id, decider, content),
            encoding="utf-8")

    def append_path(self, **overrides):
        payload = {
            "task_id": TASK, "evd_type": "换路径",
            "description": "连续换法登记。" + GOAL,
            "basis": BASIS,
            "artifacts": "evidence-log.md",
            "actor": "coordinator", "date": "2026-12-19", "gate": "G6",
            "conclusion": "✅ 完成",
            "path_trigger_id": "t-{0}".format(overrides.pop("n", 1)),
            "path_trigger_review": "REVIEW-{0}-R3".format(TASK),
            "path_switch_type": "narrow-step",
            "path_unresolved_findings": "The reviewed step is still failing",
            "path_line": "record_only",
        }
        payload.update(overrides)
        return gs.evidence_append(
            task_id=payload["task_id"], evd_type=payload["evd_type"],
            description=payload["description"], basis=payload["basis"],
            artifacts=payload["artifacts"], actor=payload["actor"],
            date=payload["date"], gate=payload["gate"],
            conclusion=payload["conclusion"],
            governance_dir=self.gov, repo_root=self.root,
            path_trigger_id=payload["path_trigger_id"],
            path_trigger_review=payload["path_trigger_review"],
            path_switch_type=payload["path_switch_type"],
            path_unresolved_findings=payload["path_unresolved_findings"],
            path_line=payload["path_line"],
            operation_id=payload.get("operation_id") or None)

    def rows(self):
        text = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        return [line for line in text.split("\n")
                if line.strip().startswith("| EVD-")]

    def row_cells(self):
        return [gs._split_row(line) for line in self.rows()]

    def row_of_type(self, evd_type):
        return [cells for cells in self.row_cells() if cells[2] == evd_type]

    def state(self):
        return gb.task_line_state(self.gov, TASK)

    def add_evd(self, evd_id="EVD-960"):
        path = self.gov / "evidence-log.md"
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text + "| {0} | {1} | 证据 | New evidence row for the task line | "
            "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n".format(
                evd_id, TASK), encoding="utf-8")
        return evd_id

    def seed_review(self, round_n, verdict, *, task=TASK):
        import authority_ledger
        from datetime import datetime, timezone
        payload = {
            "review_id": "REVIEW-{0}-R{1}".format(task, round_n),
            "task_id": task, "round": round_n, "verdict": verdict,
            "reviewer": "Code Reviewer", "report_path": "report.md",
            "report_sha256": "0" * 64, "commit": "git:unavailable",
            "worktree": "clean", "bindings": [], "scope": "full",
            "loop_binding": {"unit": task, "gate": "G6",
                             "iteration": 0, "attempt": round_n},
        }
        authority_ledger.LedgerWriter(
            self.gov, actor="review_record",
            now_fn=lambda: datetime(2026, 12, 19, 12, 0, 0,
                                    tzinfo=timezone.utc)).transact(
                [("review_recorded", payload)])


class TaskLineValidationTests(TaskLineTestCase):
    """§3.8 — one validation for every channel (design 5.3 item 9)."""

    def test_path_type_requires_every_path_field(self):
        refused = gs.evidence_append(
            task_id=TASK, evd_type="换路径",
            description="连续换法登记。" + GOAL, basis=BASIS,
            artifacts="evidence-log.md", governance_dir=self.gov,
            repo_root=self.root)
        self.assertTrue(refused.get("error"), refused)
        self.assertEqual("schema_violation", refused["code"])
        self.assertEqual([], self.rows())

    def test_path_mode_rejects_the_same_shapes_as_path_switch(self):
        cases = [
            {"path_switch_type": "not-a-menu-id"},
            {"path_trigger_review": "R3"},
            {"path_line": "elsewhere"},
            {"path_trigger_id": ""},
            {"path_unresolved_findings": "   "},
        ]
        for index, overrides in enumerate(cases, 1):
            with self.subTest(case=overrides):
                refused = self.append_path(n=index, **overrides)
                self.assertTrue(refused.get("error"), refused)
                self.assertEqual("schema_violation", refused["code"])
        self.assertEqual([], self.rows())

    def test_shared_validator_is_one_function_for_both_channels(self):
        fields, problem = gb.validate_path_record_fields(
            trigger_id="t-1", trigger_review="REVIEW-{0}-R3".format(TASK),
            switch_type="narrow-step", line="record_only",
            unresolved_findings="The reviewed step is still failing")
        self.assertIsNone(problem)
        self.assertEqual("record_only", fields["line"])
        _fields, problem = gb.validate_path_record_fields(
            trigger_id="t-1", trigger_review="REVIEW-{0}-R3".format(TASK),
            switch_type="not-a-menu-id", line="record_only",
            unresolved_findings="Still failing")
        self.assertIn("switch_type", problem)

    def test_the_task_line_row_types_are_one_vocabulary(self):
        """The writer (governance_store) and the reader (goal_bridge) agree."""
        self.assertEqual(gs.PATH_SWITCH_EVD_TYPE, gb.TASK_LINE_PATH_TYPE)
        self.assertEqual(gs.PATH_SWITCH_PARKED_EVD_TYPE,
                         gb.TASK_LINE_PARKED_TYPE)

    def test_direct_parking_row_write_is_refused(self):
        """N-4: the parking row is writer-only; a direct write would fake a
        parking (or lift one) with no new information at all."""
        refused = gs.evidence_append(
            task_id=TASK, evd_type="换路径-停放",
            description="伪造的停放记录，不应写入。" + GOAL, basis=BASIS,
            artifacts="evidence-log.md", governance_dir=self.gov,
            repo_root=self.root)
        self.assertTrue(refused.get("error"), refused)
        self.assertEqual("schema_violation", refused["code"])
        self.assertIn("不能直接登记", refused["detail"])
        self.assertIn("--type 换路径", refused["detail"])
        self.assertEqual([], self.rows())

    def test_direct_rows_without_the_machine_marker_are_not_counted(self):
        path = self.gov / "evidence-log.md"
        path.write_text(
            path.read_text(encoding="utf-8")
            + "| EVD-970 | {0} | 换路径 | Hand-written row, no marker | "
              "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n"
              .format(TASK), encoding="utf-8")
        state = self.state()
        self.assertTrue(state["ok"], state)
        self.assertEqual(0, state["count"])
        self.assertIsNone(state["parked_row"])


class TaskLineCountingTests(TaskLineTestCase):
    """§3.1/§3.8 — per-task count, pass clears, third switch parks."""

    def test_path_row_carries_the_machine_marker_at_the_evidence_tail(self):
        result = self.append_path()
        self.assertFalse(result.get("error"), result)
        cells = self.row_of_type("换路径")[-1]
        self.assertIn(
            "path-switch evidence: trigger_id=t-1; "
            "trigger_review=REVIEW-{0}-R3; switch_type=narrow-step; "
            "line=record_only; unresolved_findings=The reviewed step is "
            "still failing".format(TASK), cells[4])
        state = self.state()
        self.assertEqual(1, state["count"])
        self.assertEqual(["narrow-step"], state["used_types"])
        # §3.8 counts ``line=record_only`` rows only: a goal-backed row is
        # another line's record and never grows the task count.
        goal_backed = self.append_path(n=2, path_line="goal=goal-x")
        self.assertFalse(goal_backed.get("error"), goal_backed)
        self.assertEqual(1, self.state()["count"])

    def test_suffixed_trigger_round_rows_still_count(self):
        """N-2: validation accepts ``REVIEW-<task>-R<n>-<suffix>`` ids and the
        reader must read the same shape back (real ledgers carry them)."""
        reviewed = "REVIEW-{0}-R3-code-review".format(TASK)
        result = self.append_path(path_trigger_review=reviewed)
        self.assertFalse(result.get("error"), result)
        state = self.state()
        self.assertEqual(1, state["count"], state)
        self.assertEqual(reviewed,
                         state["rows"][-1]["marker"]["trigger_review"])

    def test_semicolon_in_unresolved_findings_survives_the_k2_read(self):
        """KI1 item 4 (K2 review M-1): K2 used to split the marker on ';' and
        truncate the finding text.  The read now delegates to the bridge
        parser, whose regex stops at the machine tail, so a finding that
        contains a semicolon reads back whole — all five fields equal the
        values the real writer stored."""
        from checks import review_domain

        written = "finding A; finding B"
        result = self.append_path(path_unresolved_findings=written)
        self.assertFalse(result.get("error"), result)
        cells = self.row_of_type("换路径")[-1]
        fields, problems = review_domain._parse_switch_marker(cells[4], cells[3])
        self.assertEqual([], problems)
        self.assertEqual(
            {"trigger_id": "t-1",
             "trigger_review": "REVIEW-{0}-R3".format(TASK),
             "switch_type": "narrow-step",
             "line": "record_only",
             "unresolved_findings": written},
            fields)

    def test_third_consecutive_path_row_appends_the_parking_row(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index in range(1, 3):
            self.assertFalse(self.append_path(
                n=index, path_switch_type=types[index - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * index)
            ).get("error"))
        self.assertEqual(2, self.state()["count"])
        parked = self.append_path(
            n=3, path_switch_type=types[2],
            path_trigger_review="REVIEW-{0}-R9".format(TASK))
        self.assertFalse(parked.get("error"), parked)
        rows = self.row_cells()
        self.assertEqual(["换路径", "换路径", "换路径", "换路径-停放"],
                         [cells[2] for cells in rows])
        parking = rows[-1]
        # §3.8 literal shape: the parking row is ``| EVD-n | <task> |
        # 换路径-停放 |`` — K1's guard reads exactly these cells.
        self.assertEqual(TASK, parking[1])
        self.assertEqual("换路径-停放", parking[2])
        self.assertIn(TASK, parking[3])
        self.assertIn("换路径", parking[3])
        task_line = parked["task_line"]
        self.assertTrue(task_line["parked"])
        self.assertEqual(parking[0], task_line["parked_evidence_id"])
        self.assertEqual(3, task_line["count"])
        self.assertIn("task-row-update", task_line["task_row_update_command"])
        self.assertIn("--to blocked", task_line["task_row_update_command"])
        self.assertIn("governance_id=" + parking[0],
                      task_line["task_row_update_command"])
        # N-1: the parking row names its own exit (the evidence channel).
        self.assertIn("evidence-append --type 换路径", parking[3])
        # The writer never flips the task row itself.
        tracker = (self.gov / "plan-tracker.md").read_text(encoding="utf-8")
        self.assertIn("⏳ 待执行", tracker)
        state = self.state()
        self.assertEqual(parking[0], state["parked_row"])

    def test_task_line_decision_runs_under_the_target_lock(self):
        """N-5: the count/parking decision is taken inside the write lock.

        A decision taken outside could go stale between two concurrent
        registrations; the spy records whether the state read happened
        while the target lock was held.
        """
        import goal_bridge as bridge_module
        from unittest import mock
        real_state = bridge_module.task_line_state
        real_lock = gs._TargetLock
        held = {"value": False}
        reads = []

        class TrackingLock(real_lock):
            def __enter__(self):
                entered = super().__enter__()
                held["value"] = True
                return entered

            def __exit__(self, *exc_info):
                held["value"] = False
                return super().__exit__(*exc_info)

        def spy(governance_dir, task_id):
            reads.append(held["value"])
            return real_state(governance_dir, task_id)

        with mock.patch.object(gs, "_TargetLock", TrackingLock), \
                mock.patch.object(bridge_module, "task_line_state",
                                  side_effect=spy):
            self.assertFalse(self.append_path().get("error"))
        self.assertTrue(reads, reads)
        self.assertTrue(all(reads), reads)

    def test_world_recovery_payload_names_the_parking_row(self):
        """N-8: the rows are written but the operation ledger failed; the
        same operation id recovers and discloses the parking row + command."""
        from unittest import mock
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index in (1, 2):
            self.assertFalse(self.append_path(
                n=index, path_switch_type=types[index - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(
                    TASK, 3 * index)).get("error"))
        real_transaction = gs._ledger_transaction
        failed = {"value": False}

        def flaky(governance_dir, mutate, timeout_seconds=10.0):
            if not failed["value"]:
                failed["value"] = True
                raise RuntimeError("operation ledger down")
            return real_transaction(governance_dir, mutate,
                                    timeout_seconds=timeout_seconds)

        with mock.patch.object(gs, "_ledger_transaction", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                self.append_path(
                    n=3, path_switch_type=types[2],
                    path_trigger_review="REVIEW-{0}-R9".format(TASK),
                    operation_id="op-0123456789abcdef0123456789abcdef")
            recovered = self.append_path(
                n=3, path_switch_type=types[2],
                path_trigger_review="REVIEW-{0}-R9".format(TASK),
                operation_id="op-0123456789abcdef0123456789abcdef")
        self.assertFalse(recovered.get("error"), recovered)
        self.assertEqual("world_recovery", recovered.get("replay_source"))
        rows = self.row_cells()
        self.assertEqual(4, len(rows), rows)
        parking_ids = [cells[0] for cells in rows
                       if cells[2] == "换路径-停放"]
        self.assertEqual(1, len(parking_ids))
        task_line = recovered["task_line"]
        self.assertTrue(task_line["recovered"])
        self.assertTrue(task_line["parked"])
        self.assertEqual(parking_ids[0], task_line["parked_evidence_id"])
        self.assertIn("task-row-update", task_line["task_row_update_command"])
        self.assertIn("governance_id=" + parking_ids[0],
                      task_line["task_row_update_command"])

    def test_pass_review_round_clears_the_task_count(self):
        for index in (1, 2):
            self.assertFalse(self.append_path(
                n=index, date="2026-12-17",
                path_trigger_review="REVIEW-{0}-R{1}".format(
                    TASK, index)).get("error"))
        self.assertEqual(2, self.state()["count"])
        self.seed_review(5, "APPROVED_WITH_NOTES")  # dated 2026-12-19
        # The pass is newer than both path rows: the segment starts over.
        self.assertEqual(0, self.state()["count"])
        self.assertFalse(self.append_path(
            n=3, date="2026-12-20",
            path_trigger_review="REVIEW-{0}-R9".format(TASK)).get("error"))
        self.assertEqual(1, self.state()["count"])
        self.assertIsNone(self.state()["parked_row"])

    def test_parked_task_line_requires_new_information(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index in (1, 2, 3):
            self.assertFalse(self.append_path(
                n=index, path_switch_type=types[index - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(
                    TASK, 3 * index)).get("error"))
        parked = self.state()
        self.assertEqual(3, parked["count"])
        self.assertTrue(parked["parked_row"])
        refused = self.append_path(
            n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R12".format(TASK))
        self.assertTrue(refused.get("error"), refused)
        self.assertEqual("schema_violation", refused["code"])
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("EVD-<n>", refused["detail"])
        # A NEW decision row lifts the parking (the count does not reset).
        accepted = self.append_path(
            n=5, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R12".format(TASK),
            description="带新的用户裁决 DEC-950 再登记。" + GOAL)
        self.assertFalse(accepted.get("error"), accepted)
        state = self.state()
        self.assertEqual(4, state["count"])
        self.assertIsNone(state["parked_row"])

    def test_parked_task_line_accepts_a_new_evd_row(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index in (1, 2, 3):
            self.assertFalse(self.append_path(
                n=index, path_switch_type=types[index - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(
                    TASK, 3 * index)).get("error"))
        evd_id = self.add_evd()
        refused = self.append_path(
            n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R12".format(TASK),
            description="引用了别处提过的编号 EVD-9999。" + GOAL)
        self.assertEqual("schema_violation", refused["code"], refused)
        accepted = self.append_path(
            n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R12".format(TASK),
            description="新的证据行 {0}。" .format(evd_id) + GOAL)
        self.assertFalse(accepted.get("error"), accepted)
        self.assertIsNone(self.state()["parked_row"])

    def test_terminal_task_rows_keep_the_evidence_row_without_a_flip(self):
        for status_cell, state_name in (
                ("已审查", "approved"), ("✅ 完成", "completed"),
                ("committed 已发布", "committed")):
            with self.subTest(state=state_name):
                self.set_task_state(status_cell)
                (self.gov / "evidence-log.md").write_text(
                    _evidence_header(), encoding="utf-8")
                types = [item["id"] for item in gb.SWITCH_MENU]
                for index in (1, 2, 3):
                    payload = self.append_path(
                        n=index, path_switch_type=types[index - 1],
                        path_trigger_review="REVIEW-{0}-R{1}".format(
                            TASK, 3 * index))
                    if index == 3:
                        self.assertFalse(payload.get("error"), payload)
                        task_line = payload["task_line"]
                        self.assertTrue(task_line["parked"])
                        self.assertEqual(state_name, task_line["task_row_state"])
                        self.assertFalse(task_line["task_row_update_required"])
                        self.assertNotIn("task-row-update",
                                         task_line["task_row_update_command"] or "")
                        self.assertIn("只留证据行与披露", task_line["disclosure"])
                self.assertEqual(1, len(self.row_of_type("换路径-停放")))


class TaskLineStorageTests(TaskLineTestCase):
    """§3.1/§3.8 — mixed lines keep two storages, archives stay readable."""

    def test_mixed_line_storages_do_not_clear_each_other(self):
        goal_path = self.gov / "goal-bridge" / "goal-k5.json"
        goal_path.parent.mkdir()
        goal_path.write_text(json.dumps({
            "goal_id": "goal-k5", "task_ref": TASK, "state": "RUNNING",
            "path_state": {"line_pending": {LINE: {
                "trigger_id": "line-token",
                "trigger_review": "REVIEW-{0}-R3".format(TASK),
                "trigger_source": "review_segment_limit"}}},
        }), encoding="utf-8")
        self.assertFalse(self.append_path(n=1).get("error"))
        self.assertFalse(self.append_path(n=2).get("error"))
        self.assertEqual(2, self.state()["count"])
        data = json.loads(goal_path.read_text(encoding="utf-8"))
        self.assertEqual("line-token",
                         data["path_state"]["line_pending"][LINE]["trigger_id"])
        # Clearing the target line's marker does not touch the task count.
        data["path_state"]["line_pending"] = {}
        goal_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(2, self.state()["count"])
        # And a task-level pass does not clear the target line's marker.
        data["path_state"]["line_pending"] = {LINE: {"trigger_id": "line-token"}}
        goal_path.write_text(json.dumps(data), encoding="utf-8")
        self.seed_review(6, "APPROVED")
        self.assertEqual(0, self.state()["count"])
        data = json.loads(goal_path.read_text(encoding="utf-8"))
        self.assertIn(LINE, data["path_state"]["line_pending"])

    def test_archived_parking_row_is_still_read_by_the_guard(self):
        import review_record
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "# 归档证据\n\n"
            "| EVD-800 | {0} | 换路径 | Earlier switch row | 事实依据 | - "
            "| coordinator | 2026-11-01 | G6 | 已登记 |\n"
            "| EVD-801 | {0} | 换路径-停放 | Line parked after three "
            "switches | 事实依据 | - | coordinator | 2026-11-02 | G6 | 已停放 |\n"
            .format(TASK), encoding="utf-8")
        self.assertEqual("EVD-801", gb.task_line_parked_row(self.gov, TASK))
        refused = review_record.line_parked_guard(
            TASK, "G6", 9, governance_dir=self.gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("line_parked", refused["details"]["cause_key"])
        self.assertIn("EVD-801", refused["error"])
        # N-1: the task-level exit is the evidence channel, not the
        # goal-level path-switch (that one needs a goal artifact).
        self.assertIn("evidence-append --type 换路径", refused["error"])
        for option in ("--path-trigger-id", "--path-trigger-review",
                       "--path-switch-type", "--path-unresolved-findings",
                       "--path-line"):
            self.assertIn(option, refused["error"])

    def test_guard_keeps_reading_when_the_bridge_module_is_unavailable(self):
        """K1's contract: the guard works without the bridge module.

        The post-commit fixture replaces ``sys.modules['goal_bridge']``
        with a minimal object; the guard's parking read must then fall back
        to the same evidence source instead of failing the registration.
        """
        import types
        from unittest import mock
        import review_record
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "| EVD-801 | {0} | 换路径-停放 | Line parked after three "
            "switches | 事实依据 | - | coordinator | 2026-11-02 | G6 | 已停放 |\n"
            .format(TASK), encoding="utf-8")
        with mock.patch.dict(sys.modules,
                             {"goal_bridge": types.SimpleNamespace()}):
            self.assertEqual(
                "EVD-801",
                review_record._task_line_parked_row(self.gov, TASK))

    def test_hot_parking_row_supersedes_the_archived_one(self):
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "| EVD-800 | {0} | 换路径-停放 | Archived parking | 事实依据 | - "
            "| coordinator | 2026-11-02 | G6 | 已停放 |\n".format(TASK),
            encoding="utf-8")
        self.assertEqual("EVD-800", gb.task_line_parked_row(self.gov, TASK))
        self.assertFalse(self.append_path(
            n=1, description="带新的用户裁决 DEC-950 再登记。" + GOAL).get("error"))
        self.assertIsNone(gb.task_line_parked_row(self.gov, TASK))


class RecordGateCliTests(TaskLineTestCase):
    """§3.1 (N-16) — the CLI ``record --gate`` computes the exact line."""

    def _run(self, *argv):
        import contextlib
        import io
        args = gb.build_parser().parse_args(
            ["goal-bridge", "--goal", "goal-x", *argv])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = gb.cmd_goal_bridge(args, governance_dir=self.gov)
        return code, json.loads(buffer.getvalue())

    def _parked_goal(self):
        path = self.gov / "goal-bridge" / "goal-x.json"
        path.parent.mkdir()
        path.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-x", "state": "RUNNING",
            "task_ref": TASK, "revision": 2,
            "rules_version": read_active_version() or "unknown",
            "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "task_ref": TASK,
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {}}],
                "line_parked": {LINE: {
                    "trigger_id": "t", "parked_at": "2026-12-19T00:00:00",
                    "handoff": {"trigger_review": "REVIEW-FIX-690-R3"}}},
                "switch_pending": False, "parked": False,
                "consecutive_empty_paths": 0, "path_has_accepted": False,
                "empty_segment_path_ids": [], "refusals": 0,
                "refusal_history": [], "line_pending": {},
                "line_paths": {}, "line_switch_index": {},
            },
        }), encoding="utf-8")
        return path

    def test_gate_refuses_exactly_the_parked_line(self):
        path = self._parked_goal()
        code, payload = self._run(
            "--action", "record", "--task", TASK, "--gate", "G6",
            "--rounds", "1")
        self.assertEqual(2, code, payload)
        self.assertEqual(gb.CODE_PATH_SWITCH_REQUIRED, payload["code"])
        self.assertIn(LINE, payload["detail"])
        # Another gate on the same goal records normally.
        code, payload = self._run(
            "--action", "record", "--task", TASK, "--gate", "G7",
            "--rounds", "1")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("allowed"), payload)
        self.assertTrue(path.is_file())

    def test_gate_without_task_is_refused(self):
        self._parked_goal()
        code, payload = self._run(
            "--action", "record", "--gate", "G6", "--rounds", "1")
        self.assertEqual(2, code, payload)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, payload["code"])
        self.assertIn("--task", payload["detail"])


if __name__ == "__main__":
    unittest.main()
