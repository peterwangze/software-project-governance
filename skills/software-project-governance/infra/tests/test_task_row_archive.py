"""Single-row archives preserve task bytes and the legacy archive contracts."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_INFRA_DIR = Path(__file__).resolve().parents[1]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import archive
from archive_migration_engine import _build_archive_header, _render_archive_file_text
from archive_parsing import compose_task_archive_lines, rewrite_hot_tracker_lines
from governance_archive_data import GovernanceDataSource
from task_priority import parse_archive_index_completed_ids, read_archive_index_completed_ids
import task_row_archive
from task_row_archive import ArchiveRowError
import task_row_update as writer


ROW_OPERATION = "op-" + "a" * 32
ARCHIVE_OPERATION = "op-" + "b" * 32
COMPACT_ROW = f"| **P1** | FIX-901 | 整理 | — | 1.4.2 | 完成校验 | ✅ committed〔{ROW_OPERATION}〕 |"
LEGACY_ROW = "| FIX-902 | Existing | P2 | — | 1.2.1 | — | — | — | — | 已完成 |"
TRACKER_HEADER = (
    "# Project", "## 当前活跃事项", "### 优先级一览",
    "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |",
    "| --- | --- | --- | --- | --- | --- | --- |",
)
OTHER_ROW = "| P2 | FIX-904 | Keep | — | 1.4.2 | Keep unchanged | triaged |"


def _volume(version, row, *, table_header=None):
    header = _build_archive_header(version, version, "tasks", 1)
    lines = compose_task_archive_lines([], [(version, row)], table_header=table_header)
    return _render_archive_file_text(header, lines)


class ArchiveReaderTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.gov = self.root / ".governance"
        self.tasks = self.gov / "archive" / "tasks"
        self.tasks.mkdir(parents=True)
        patcher = patch.object(archive, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reads_compact_batch_task_alongside_legacy_completed_rows(self):
        first = self.tasks / "v1.4.2~v1.4.2.md"
        second = self.tasks / "v1.2.1~v1.2.1.md"
        first.write_text(_volume("1.4.2", COMPACT_ROW), encoding="utf-8")
        second.write_text(_volume("1.2.1", LEGACY_ROW), encoding="utf-8")
        archive.build_index()
        source = GovernanceDataSource(self.gov)
        self.assertEqual(source.get_all_completed_task_ids(), {"FIX-901", "FIX-902"})
        self.assertEqual(source.get_all_task_ids(), {"FIX-901", "FIX-902"})
        self.assertTrue(archive.verify_archive_integrity()["pass"])

    def test_indexes_original_status_column_and_explicit_version(self):
        path = self.tasks / f"task-row-{ARCHIVE_OPERATION}.md"
        # A recognized older layout has 状态 before both 优先级 and 备注.
        header = ("| ID | 阶段 | 任务项 | 状态 | 优先级 | 备注 |", "| --- | --- | --- | --- | --- | --- |")
        row = f"| FIX-903 | 归档 | Keep exact | ✅ committed〔{ROW_OPERATION}〕 | P1 | remark |"
        content = _volume("1.4.5", row + "\r", table_header=header)
        path.write_bytes(content.encode("utf-8"))
        archive.build_index()
        index = (self.gov / "archive" / "index.md").read_text(encoding="utf-8")
        self.assertIn(f"| FIX-903 | 已完成 | 1.4.5 | archive/tasks/{path.name} |", index)
        self.assertEqual(read_archive_index_completed_ids(self.gov), {"FIX-903"})
        entry, = GovernanceDataSource(self.gov).get_all_completed_task_entries()
        self.assertEqual(entry["version"], "1.4.5")
        self.assertIn(ROW_OPERATION, entry["status"])
        self.assertIn((row + "\r\n").encode("utf-8"), path.read_bytes())
        self.assertTrue(archive.verify_archive_integrity()["pass"])
        self.assertFalse(archive.rollback_last_migration()["success"])
        self.assertEqual(path.read_bytes(), content.encode("utf-8"))

    def test_rendering_index_is_read_only(self):
        text, result = archive._render_archive_index()
        self.assertIn("## Task 索引", text)
        self.assertEqual(result["task_entries"], 0)
        self.assertFalse((self.tasks.parent / "index.md").exists())

    def test_single_row_removal_does_not_mark_entire_version(self):
        lines = ["### v1.4.2 — Current", COMPACT_ROW, ""]
        row = [(1, COMPACT_ROW, "FIX-901", "1.4.2")]
        base = rewrite_hot_tracker_lines(lines, row, [], "1.4.2", "1.4.2")
        single = rewrite_hot_tracker_lines(
            lines, row, [], "1.4.2", "1.4.2", mark_version_headers=False)
        self.assertEqual(base[0], lines[0] + " [已归档]")
        self.assertEqual(single, [lines[0], ""])


class ArchiveOperationTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.hot = self.gov / "plan-tracker.md"
        self.volume = self.gov / "archive" / "tasks" / f"task-row-{ARCHIVE_OPERATION}.md"
        self.index = self.gov / "archive" / "index.md"
        self.ledger = writer._ledger_path_for(self.hot)
        patcher = patch.object(archive, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._seed()

    def _seed(self, row=COMPACT_ROW, *, state="committed", task="FIX-901"):
        self.original = "\r\n".join((*TRACKER_HEADER, row, OTHER_ROW, "", "### v1.4.2 — Plan", "")).encode("utf-8")
        self.hot.write_bytes(self.original)
        receipt = {"record_kind": writer.RECEIPT_RECORD_KIND, "operation_id": ROW_OPERATION,
                   "task_id": task, "to_state": state, "row_after_sha256": writer.row_sha256(row)}
        self.ledger.write_text(json.dumps(receipt) + "\n", encoding="utf-8")

    def _archive(self, **kwargs):
        return archive.archive_task_row(task="FIX-901", operation_id=ARCHIVE_OPERATION, **kwargs)

    def _undo(self, **kwargs):
        return archive.archive_task_row(operation_id=ARCHIVE_OPERATION, undo=True, **kwargs)

    def _snapshot(self):
        return {path.relative_to(self.root): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def test_cli_dry_run_and_exact_round_trip(self):
        snapshot = self._snapshot()
        preview = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "archive.py"), "archive-row", "--task", "FIX-901",
             "--dry-run", "--project-root", str(self.root), "--operation-id", ARCHIVE_OPERATION],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("Dry-run: would archive FIX-901 (1.4.2)", preview.stdout)
        self.assertEqual(self._snapshot(), snapshot)
        result = self._archive(version="1.5.0")
        self.assertIn("1.5.0", result["details"])
        self.assertNotIn(b"FIX-901", self.hot.read_bytes())
        self.assertIn((COMPACT_ROW + "\r\n").encode("utf-8"), self.volume.read_bytes())
        self.assertIn("### v1.5.0", self.volume.read_text(encoding="utf-8"))
        self.assertIn("### v1.4.2 — Plan", self.hot.read_text(encoding="utf-8"))
        source = GovernanceDataSource(self.gov)
        self.assertEqual(source.get_all_task_ids(), {"FIX-901", "FIX-904"})
        self.assertEqual(source.get_all_completed_task_ids(), {"FIX-901"})
        self.assertEqual(read_archive_index_completed_ids(self.gov), {"FIX-901"})
        self.assertTrue(archive.verify_archive_integrity()["pass"])
        snapshot = self._snapshot()
        self.assertIn("original position", self._undo(dry_run=True)["details"])
        self.assertEqual(self._snapshot(), snapshot)
        self._undo()
        self.assertEqual(self.hot.read_bytes(), self.original)
        self.assertFalse(self.volume.exists())
        self.assertEqual(read_archive_index_completed_ids(self.gov), set())
        self.assertTrue(archive.verify_archive_integrity()["pass"])

    def test_undo_keeps_later_hot_edits_and_uses_table_tail(self):
        self._archive()
        moved = OTHER_ROW.replace("Keep unchanged", "Later edit")
        updated = self.hot.read_bytes().replace(OTHER_ROW.encode(), moved.encode())
        self.hot.write_bytes(updated)
        self.assertIn("active task table end", self._undo()["details"])
        self.assertEqual(self.hot.read_bytes(), updated.replace(
            (moved + "\r\n").encode(), (moved + "\r\n" + COMPACT_ROW + "\r\n").encode()))

    def test_undo_rejects_duplicate_row_or_conflicting_active_table(self):
        self._archive()
        archived = self.hot.read_bytes()
        duplicate = archived.replace(
            (OTHER_ROW + "\r\n").encode(), (OTHER_ROW + "\r\n" + COMPACT_ROW + "\r\n").encode())
        widened = archived.replace("验收要求 | 状态 |".encode(), "验收要求 | 备注 | 状态 |".encode())
        widened = widened.replace((TRACKER_HEADER[-1] + "\r\n").encode(),
                                   (TRACKER_HEADER[-1] + " --- |\r\n").encode())
        for modified, reason in ((duplicate, "already exists in the hot tracker"),
                                 (widened, "changed columns")):
            with self.subTest(reason=reason):
                self.hot.write_bytes(modified)
                snapshot = self._snapshot()
                with self.assertRaisesRegex(ArchiveRowError, reason):
                    self._undo(dry_run=True)
                self.assertEqual(self._snapshot(), snapshot)

    def test_primary_creation_and_completed_table_archive_use_their_own_spans(self):
        header, separator = TRACKER_HEADER[-2:]
        completed_heading = "### 本轮及历次已完成事项"
        text = "\r\n".join((*TRACKER_HEADER, OTHER_ROW, "", completed_heading, "",
                             header, separator, COMPACT_ROW, "", "## 版本规划", ""))
        self.hot.write_bytes(text.encode("utf-8"))
        create = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"), "--project-root", str(self.root),
             "task-row-create", "--task", "FIX-905", "--title", "Create in main table",
             "--priority", "P1", "--acceptance", "Confirm the selected table"],
            capture_output=True)
        self.assertEqual(create.returncode, 0, (create.stdout, create.stderr))
        original = self.hot.read_bytes()
        self.assertLess(original.index(b"FIX-905"), original.index(completed_heading.encode("utf-8")))
        self._archive()
        self.assertNotIn(b"FIX-901", self.hot.read_bytes())
        self.assertIn(b"FIX-905", self.hot.read_bytes())
        self._undo()
        self.assertEqual(self.hot.read_bytes(), original)

    def test_undo_refuses_an_ambiguous_same_heading_table_after_neighbor_drift(self):
        self._archive()
        header, separator = TRACKER_HEADER[-2:]
        original = self.hot.read_bytes()
        first_edit = original.replace(OTHER_ROW.encode(), OTHER_ROW.replace("Keep unchanged", "Edited").encode())
        repeated = "\r\n".join((header, separator, OTHER_ROW.replace("FIX-904", "FIX-906"), ""))
        self.hot.write_bytes(first_edit.replace("### v1.4.2".encode(), (repeated + "\r\n### v1.4.2").encode()))
        snapshot = self._snapshot()
        with self.assertRaisesRegex(ArchiveRowError, "original task table is ambiguous"):
            self._undo()
        self.assertEqual(self._snapshot(), snapshot)

    def test_undo_refuses_duplicate_in_another_hot_section(self):
        self._archive()
        header, separator = TRACKER_HEADER[-2:]
        foreign = "\r\n".join(("", "## Other work", "", header, separator, COMPACT_ROW, ""))
        self.hot.write_bytes(self.hot.read_bytes() + foreign.encode("utf-8"))
        snapshot = self._snapshot()
        with self.assertRaisesRegex(ArchiveRowError, "already exists in the hot tracker"):
            self._undo()
        self.assertEqual(self._snapshot(), snapshot)

    def test_archive_refuses_foreign_and_duplicate_writer_receipts(self):
        original_receipt = json.loads(self.ledger.read_text(encoding="utf-8"))
        for target_file in (str(self.gov / "foreign-plan.md"), "other/.governance/plan-tracker.md"):
            with self.subTest(target=target_file):
                receipt = {**original_receipt, "target_file": target_file}
                self.ledger.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
                snapshot = self._snapshot()
                with self.assertRaisesRegex(ArchiveRowError, "belongs to a different task table"):
                    self._archive(dry_run=True)
                self.assertEqual(self._snapshot(), snapshot)
        duplicate = json.dumps(original_receipt) + "\n"
        self.ledger.write_text(duplicate * 2, encoding="utf-8")
        with self.assertRaisesRegex(ArchiveRowError, "duplicate receipts"):
            self._archive()
        self.assertEqual(self.hot.read_bytes(), self.original)
        self.assertFalse(self.volume.exists())
        compatible = {**original_receipt, "target_file": r".governance\plan-tracker.md"}
        self.ledger.write_text(json.dumps(compatible) + "\n", encoding="utf-8")
        self._archive()
        self._undo()
        self.assertEqual(self.hot.read_bytes(), self.original)

    def test_competing_archive_commands_publish_only_one_volume(self):
        cli = [sys.executable, str(_INFRA_DIR / "archive.py"), "--project-root", str(self.root),
               "archive-row", "--task", "FIX-901", "--operation-id"]
        processes = [subprocess.Popen([*cli, operation], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for operation in (ARCHIVE_OPERATION, "op-" + "c" * 32)]
        try:
            codes = [process.wait(timeout=15) for process in processes]
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                process.communicate()
        self.assertEqual(sorted(codes), [0, 1])
        self.assertEqual(len(list(self.volume.parent.glob("task-row-*.md"))), 1)
        self.assertEqual(read_archive_index_completed_ids(self.gov), {"FIX-901"})
        self.assertTrue(archive.verify_archive_integrity()["pass"])

    def test_digit_bearing_task_prefix_resolves_only_for_native_index_entries(self):
        task = "R5-001"
        self._seed(COMPACT_ROW.replace("FIX-901", task), task=task)
        archive.archive_task_row(task=task, operation_id=ARCHIVE_OPERATION)
        self.assertEqual(read_archive_index_completed_ids(self.gov), {task})
        self.assertEqual(GovernanceDataSource(self.gov).get_all_completed_task_ids(), {task})
        historical = "## Task 索引\n| R5-002 | 已完成 | 1.4.2 | archive/tasks/legacy.md |\n"
        unrelated = f"## Task 索引\n| R5-003 | 已完成 | 1.4.2 | archive/evidence/task-row-{ARCHIVE_OPERATION}.md |\n"
        self.assertEqual(parse_archive_index_completed_ids(historical), set())
        self.assertEqual(parse_archive_index_completed_ids(unrelated), set())
        self._undo()
        self.assertEqual(self.hot.read_bytes(), self.original)

    def test_lost_success_output_can_replay_without_an_explicit_id(self):
        first = archive.archive_task_row(task="FIX-901")
        prior = self._snapshot()
        self.assertEqual(archive.archive_task_row(task="FIX-901"), first)
        self.assertEqual(self._snapshot(), prior)

    def test_refuses_unfinished_unanchored_or_tampered_task(self):
        for row, state, expected in (
            (COMPACT_ROW.replace("✅ committed", "approved"), "approved", "not complete"),
            (COMPACT_ROW.replace(f"〔{ROW_OPERATION}〕", ""), "committed", "--anchor"),
        ):
            with self.subTest(expected=expected):
                self._seed(row, state=state)
                with self.assertRaisesRegex(ArchiveRowError, expected):
                    self._archive(dry_run=True)
        self._seed()
        self.hot.write_bytes(self.original.replace("完成校验".encode(), "改写验收".encode()))
        with self.assertRaisesRegex(ArchiveRowError, "receipt do not match"):
            self._archive()
        self.assertFalse(self.volume.exists())

    def test_refuses_undo_of_modified_volume(self):
        self._archive()
        self.volume.write_bytes(self.volume.read_bytes() + b"later edit\n")
        snapshot = self._snapshot()
        with self.assertRaisesRegex(ArchiveRowError, "archive file changed"):
            self._undo()
        self.assertEqual(self._snapshot(), snapshot)

    def test_archive_requires_exit_then_consumes_real_writer_receipt(self):
        import loop_workflow

        self._seed(COMPACT_ROW.replace("✅ committed", "approved"), state="approved")
        loop_workflow.start(
            self.root, unit_id="FIX-901", goal="Verify row", acceptance="Command returns 7", tier="inner",
            check_command=[sys.executable, "-c", "print(7)"], expect_output="7")
        self._seed()
        with self.assertRaisesRegex(ArchiveRowError, "unfinished work units"):
            self._archive(dry_run=True)
        self._seed(COMPACT_ROW.replace("✅ committed", "approved"), state="approved")
        loop_workflow.verify_command(self.root, "FIX-901")
        result = writer.execute_update(
            target=self.hot, task_id="FIX-901", from_state="approved", to_state="completed",
            reason="Certified loop exit")
        self.assertEqual(result.code, "ok", result)
        closed = self.hot.read_bytes()
        self._archive()
        self.assertEqual(read_archive_index_completed_ids(self.gov), {"FIX-901"})
        self._undo()
        self.assertEqual(self.hot.read_bytes(), closed)

    def test_interrupted_task_row_intents_block_archive_and_undo(self):
        for path in (writer._pending_row_intent(self.hot), writer._pending_ledger_intent(self.ledger)):
            with self.subTest(path=path.name):
                path.write_text("prepared", encoding="utf-8")
                for operation in (self._archive, self._undo):
                    with self.assertRaisesRegex(ArchiveRowError, "retry the prepared task-row"):
                        operation(dry_run=True)
                path.unlink()

    def test_created_and_closed_task_round_trips_through_archive(self):
        import loop_workflow

        task = "FIX-905"
        cli = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"), "--project-root", str(self.root)]
        create = subprocess.run(
            [*cli, "task-row-create", "--task", task, "--title", "Create then archive",
             "--priority", "P1", "--acceptance", "Command returns 7", "--version", "1.4.5"],
            capture_output=True)
        self.assertEqual(create.returncode, 0, (create.stdout, create.stderr))
        loop_workflow.start(
            self.root, unit_id=task, goal="Verify created task", acceptance="Command returns 7", tier="inner",
            check_command=[sys.executable, "-c", "print(7)"], expect_output="7")
        loop_workflow.verify_command(self.root, task)
        close = subprocess.run(
            [*cli, "task-row-update", "--task", task, "--to", "completed"], capture_output=True)
        self.assertEqual(close.returncode, 0, (close.stdout, close.stderr))
        original = self.hot.read_bytes()
        result = archive.archive_task_row(task=task, operation_id=ARCHIVE_OPERATION)
        self.assertIn("1.4.5", result["details"])
        self.assertEqual(read_archive_index_completed_ids(self.gov), {task})
        self.assertTrue(archive.verify_archive_integrity()["pass"])
        self._undo()
        self.assertEqual(self.hot.read_bytes(), original)

    def test_pending_operation_refuses_index_drift_and_fences_batch_writes(self):
        real_write = writer._atomic_write

        def interrupt(path, content):
            if path == self.index:
                raise OSError("interrupt before index publication")
            real_write(path, content)

        with patch.object(writer, "_atomic_write", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "before index publication"):
                self._archive()
        self.assertIn(b"FIX-901", self.hot.read_bytes())
        self.assertTrue(self.volume.exists())
        with self.assertRaisesRegex(ArchiveRowError, "pending archive-row"):
            archive.build_index()
        self.index.write_bytes(b"user index edit")
        self.ensure_same_when_refused("archive index changed")
        self.index.unlink()
        foreign = self.volume.parent / "v1.2.1~v1.2.1.md"
        foreign.write_text(_volume("1.2.1", LEGACY_ROW), encoding="utf-8")
        self.ensure_same_when_refused("archive volume projection changed")
        foreign.unlink()
        changed_hot = self.original.replace(b"Keep unchanged", b"hot drift")
        self.hot.write_bytes(changed_hot)
        self.ensure_same_when_refused("task tracker changed")
        self.hot.write_bytes(self.original)
        self._archive()
        self.assertEqual(read_archive_index_completed_ids(self.gov), {"FIX-901"})

    def test_pending_archive_preserves_candidate_against_task_writers(self):
        real_write = writer._atomic_write

        def interrupt(path, content):
            if path == self.index:
                raise OSError("interrupt before index publication")
            real_write(path, content)

        with patch.object(writer, "_atomic_write", side_effect=interrupt):
            with self.assertRaises(OSError):
                self._archive()
        before = self.hot.read_bytes()
        update = dict(target=self.hot, task_id="FIX-904", from_state="triaged", to_state="dev",
                      reason="Start other work")
        result = writer.execute_update(**update)
        self.assertEqual(result.code, "cross_record_violation")
        self.assertIn(ARCHIVE_OPERATION, result.detail)
        create = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"), "--project-root", str(self.root),
             "task-row-create", "--task", "FIX-905", "--title", "Other work", "--priority", "P1",
             "--acceptance", "Deliver accepted result"],
            capture_output=True)
        self.assertNotEqual(create.returncode, 0)
        self.assertIn(ARCHIVE_OPERATION.encode(), create.stdout)
        self.assertEqual(self.hot.read_bytes(), before)
        self._archive()
        self.assertEqual(writer.execute_update(**update).code, "ok")

    def ensure_same_when_refused(self, expected):
        snapshots = self._snapshot()
        for dry_run in (True, False):
            with self.assertRaisesRegex(ArchiveRowError, expected):
                self._archive(dry_run=dry_run)
        self.assertEqual(self._snapshot(), snapshots)

    def test_archive_and_undo_resume_after_each_durable_replace(self):
        real_write = writer._atomic_write
        for phase, writes in (("archive", 6), ("undo", 5)):
            for cut in range(1, writes + 1):
                with self.subTest(phase=phase, cut=cut):
                    for path in (self.volume, self.index, self.gov / "archive/task-row-operations/pending.json",
                                 self.gov / "archive/task-row-operations" / f"{ARCHIVE_OPERATION}.json"):
                        path.unlink(missing_ok=True)
                    self._seed()
                    operation = self._archive if phase == "archive" else self._undo
                    if phase == "undo":
                        self._archive()
                    performed = 0

                    def fail_after(path, content):
                        nonlocal performed
                        real_write(path, content)
                        performed += 1
                        if performed == cut:
                            raise OSError("injected after durable replace")

                    with patch.object(writer, "_atomic_write", side_effect=fail_after):
                        with self.assertRaisesRegex(OSError, "after durable replace"):
                            operation()
                    operation()
                    self.assertTrue(archive.verify_archive_integrity()["pass"])
                    if phase == "archive":
                        self.assertNotIn(b"FIX-901", self.hot.read_bytes())
                        self.assertTrue(self.volume.exists())
                    else:
                        self.assertEqual(self.hot.read_bytes(), self.original)
                        self.assertFalse(self.volume.exists())

    def test_undo_recovers_after_archive_deletion_before_index_rebuild(self):
        self._archive()
        remove = task_row_archive._unlink_durable

        def interrupt(path):
            remove(path)
            if path == self.volume:
                raise OSError("interrupt after volume deletion")

        with patch.object(task_row_archive, "_unlink_durable", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "after volume deletion"):
                self._undo()
        self.assertEqual(self.hot.read_bytes(), self.original)
        self.assertFalse(self.volume.exists())
        self._undo()
        self.assertEqual(read_archive_index_completed_ids(self.gov), set())
        self.assertTrue(archive.verify_archive_integrity()["pass"])


if __name__ == "__main__":
    unittest.main()
