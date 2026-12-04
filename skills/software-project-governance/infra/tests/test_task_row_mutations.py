"""S9/S9b: real parser, governed tracker/receipt, native exits, and guard."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
import hashlib
import io
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
import time

import tempfile
import unittest
from unittest import mock

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import loop_workflow
import task_row_mutations as mutations
import task_row_update as writer
import verify_workflow as workflow


TASK = "FIX-911"
OPERATION = "op-" + "1" * 32
OTHER_OPERATION = "op-" + "2" * 32
EXAMPLE_VERSION = "3.7.2"


def _make_tracker(tmp_path):
    gov = tmp_path / ".governance"
    gov.mkdir()
    tracker = gov / "plan-tracker.md"
    template = (INFRA.parent / "core/templates/plan-tracker.md").read_text(encoding="utf-8")
    header, separator = template.split("## 当前活跃事项\n\n", 1)[1].splitlines()[:2]
    assert tuple(x.strip() for x in header.strip("|").split("|")) == mutations.ACTIVE_TASK_COLUMNS
    tracker.write_bytes((
        f"# Fixture\r\n\r\n## 当前活跃事项\r\n\r\n{header}\r\n{separator}\r\n"
        f"| P1 | FIX-910 | Prior | — | {EXAMPLE_VERSION} | Prior criterion | 已完成 |\r\n"
        "\r\n## 版本规划\r\n"
    ).encode("utf-8"))
    return tracker


def _run(tracker, *args):
    proc = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(INFRA / "verify_workflow.py"),
         "--project-root", str(tracker.parents[1]), *args],
        capture_output=True, text=True, encoding="utf-8", timeout=35,
    )
    assert proc.stdout, proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def _create(tracker, *args, op=OPERATION, priority="P1"):
    return _run(tracker, "task-row-create", "--task", TASK, "--title", "待验事项", "--priority", priority,
                "--acceptance", "验收条件", "--version", EXAMPLE_VERSION, "--depends-on", "FIX-910",
                "--operation-id", op, *args)


def _receipt(tracker):
    entries = tracker.with_suffix(".md.ops.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(entries) == 1
    return json.loads(entries[0])


def _receipt_matches(tracker, receipt, *, operation_id=OPERATION):
    row = next(line for line in tracker.read_bytes().splitlines() if TASK.encode() in line)
    assert receipt["record_kind"] == "task_row_update"
    assert receipt["operation_id"] == operation_id
    assert f"〔{operation_id}〕 |".encode() in row
    assert receipt["row_after_sha256"] == hashlib.sha256(row).hexdigest()


def _run_guard(tracker):
    with (
        mock.patch.object(workflow, "SAMPLE_PATH", tracker),
        mock.patch.object(workflow, "GOVERNANCE_DIR", tracker.parent),
    ):
        return workflow.check_governance_write_shapes(persist_state=True)


def _start(root, unit):
    loop_workflow.start(root, unit_id=unit, task=TASK, goal="Check the result", acceptance="Print 7",
                        tier="inner", check_command=[sys.executable, "-c", "print(7)"], expect_output="7")


def _pending_operation(tracker, action):
    if action == "create":
        args = ("task-row-create", "--task", TASK, "--title", "Pending writer",
                "--priority", "P1", "--acceptance", "Witness")
        return args, ("--priority", "P0"), writer.cmd_task_row_create, writer.add_create_arguments
    before = tracker.read_bytes().replace(
        b"\r\n\r\n## " + "版本规划".encode(),
        f"\r\n| P1 | {TASK} | Pending | — | {EXAMPLE_VERSION} | Witness | 🔄 进行中 |\r\n\r\n## 版本规划".encode())
    tracker.write_bytes(before)
    root = tracker.parents[1]
    _start(root, "completed-unit")
    loop_workflow.verify_command(root, "completed-unit")
    return (("task-row-update", "--task", TASK, "--to", "completed"), ("--reason", "different request"),
            writer.cmd_task_row_update, writer.add_arguments)


def _legacy_args(target, ledger, *, task="FIX-913", op=OTHER_OPERATION):
    return ("task-row-update", "--task", task, "--from", "triaged", "--to", "dev",
            "--reason", "start work", "--operation-id", op, "--file", str(target), "--ledger", str(ledger))


def _second_table(tracker, *, task="FIX-913"):
    target = tracker.with_name("other-table.md")
    target.write_bytes(tracker.read_bytes().replace(b"FIX-910", task.encode()).replace("已完成".encode(), b"triaged"))
    return target


_INTERLEAVE_CLI = r"""
from pathlib import Path
import sys
import time

infra, ledger, marker, release, phase, *argv = sys.argv[1:]
sys.path.insert(0, infra)
import task_row_update as writer
from verify_workflow import main

ledger, marker, release = (Path(name).resolve() for name in (ledger, marker, release))
atomic, append, lock = writer._atomic_write, writer._append_receipt, writer._write_lock

def pause():
    marker.touch()
    deadline = time.monotonic() + 20
    while not release.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("test did not release the ledger writer")
        time.sleep(0.01)

def write(path, *args, **kwargs):
    if phase == "replace" and path.resolve() == ledger:
        pause()
    return atomic(path, *args, **kwargs)

def append_receipt(path, *args, **kwargs):
    if phase == "append" and path.resolve() == ledger:
        pause()
    return append(path, *args, **kwargs)

def acquire(path, *args, **kwargs):
    if phase == "lock" and path.resolve() == ledger:
        marker.touch()
    return lock(path, *args, **kwargs)

writer._atomic_write, writer._append_receipt, writer._write_lock = write, append_receipt, acquire
raise SystemExit(main(argv))
"""


def _wait_for_marker(process, marker):
    deadline = time.monotonic() + 12
    while not marker.exists():
        if process.poll() is not None:
            raise AssertionError(process.communicate())
        if time.monotonic() > deadline:
            raise AssertionError(f"process did not reach {marker.name}")
        time.sleep(0.01)


class TaskRowMutationTests(unittest.TestCase):
    def _tracker(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return _make_tracker(Path(directory.name))

    def test_cli_creation_preview_replay_cas_duplicate_and_guard(self):
        tracker = self._tracker()
        before = tracker.read_bytes()
        _run_guard(tracker)
        state = sorted((p.name, p.read_bytes()) for p in tracker.parent.iterdir() if p.is_file())
        code, preview = _create(tracker, "--dry-run")
        assert code == 0 and preview["would_execute"]
        assert preview["writes_performed"] == 0 and not preview["lock_acquired"]
        assert sorted((p.name, p.read_bytes()) for p in tracker.parent.iterdir() if p.is_file()) == state
        assert _create(tracker, "--expected-revision", str(preview["observed_revision"] + 1))[0] == 4
        assert _create(tracker, priority="P3")[0] == 3
        assert _create(tracker, "--depends-on", "DEC-001")[0] == 3
        assert _create(tracker, "--depends-on", "FIX-123456")[0] == 3
        code, result = _create(tracker, "--expected-revision", str(preview["observed_revision"]))
        assert code == 0 and result["result"]["code"] == "ok"
        row = preview["preview"]["row_after"].encode("utf-8") + b"\r\n"
        assert tracker.read_bytes() == before.replace(b"\r\n\r\n## " + "版本规划".encode(),
                                                     b"\r\n" + row + b"\r\n## " + "版本规划".encode())
        _receipt_matches(tracker, _receipt(tracker))
        assert _create(tracker)[1]["result"]["detail"].startswith("replay of operation")
        assert _create(tracker, priority="P0")[0] == 4
        assert _create(tracker, op=OTHER_OPERATION)[0] == 4
        assert not _run_guard(tracker)["row_families"]["issues"]
        tracker.write_bytes(tracker.read_bytes().replace("验收条件".encode(), "手改验收".encode()))
        assert any("写后摘要不等" in x["detail"]
                   for x in _run_guard(tracker)["row_families"]["issues"])

    def test_concurrent_creation_writes_one_row_and_one_receipt(self):
        tracker = self._tracker()
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(_create, tracker)
            second = executor.submit(_create, tracker, op=OTHER_OPERATION)
            assert sorted((first.result()[0], second.result()[0])) == [0, 4]
        assert tracker.read_bytes().count(TASK.encode()) == 1
        receipt = _receipt(tracker)
        _receipt_matches(tracker, receipt, operation_id=receipt["operation_id"])

    def test_creation_does_not_cross_blank_into_an_unrelated_table(self):
        tracker = self._tracker()
        original = tracker.read_bytes()
        other = b"| Category | Count |\r\n| --- | --- |\r\n| tests | 4 |\r\n"
        boundary = b"\r\n## " + "版本规划".encode()
        tracker.write_bytes(original.replace(boundary, b"\r\n" + other + boundary))
        assert _create(tracker)[0] == 0
        text = tracker.read_bytes()
        assert text.index(TASK.encode()) < text.index(other)
        assert other + boundary in text

    def test_intake_and_loop_start_advertise_creation_without_writing_the_row(self):
        tracker = self._tracker()
        before = tracker.read_bytes()
        code, intake = _run(tracker, "change-triage", "--task", TASK, "--title", "Missing task",
                            "--priority", "P1", "--demand-source", "machine-signal",
                            "--acceptance", "Witness", "--files", "src/x.py")
        assert code == 0 and intake["task_row_missing"]
        assert "task-row-create" in intake["task_row_remedy"]
        assert "--acceptance" in intake["task_row_remedy"] and "Witness" in intake["task_row_remedy"]
        code, result = _run(tracker, "loop", "start", "--unit", "second-unit", "--task", "FIX-912",
                            "--tier", "inner", "--goal", "Read the task row", "--acceptance", "Observed")
        assert code == 0 and result["task_row_missing"], result
        assert "task-row-create --task FIX-912" in result["task_row_remedy"]
        assert tracker.read_bytes() == before

    def test_intake_marks_unwritable_text_as_an_editable_template(self):
        tracker = self._tracker()
        code, result = _run(tracker, "change-triage", "--task", TASK, "--title", "Read flags | output",
                            "--priority", "P1", "--demand-source", "machine-signal",
                            "--acceptance", "Witness", "--files", "src/x.py")
        assert code == 0
        remedy = result["task_row_remedy"]
        assert "--title <事项>" in remedy and "不能含竖线" in remedy
        assert "Read flags | output" not in remedy

    def test_intake_explains_that_legacy_table_cannot_store_dependencies(self):
        tracker = self._tracker()
        tracker.write_bytes(tracker.read_bytes().replace("依赖".encode(), "需求来源".encode()))
        loop_workflow.start(tracker.parents[1], unit_id="FIX-910", goal="Read prior proof",
                            acceptance="Check the existing result", tier="inner")
        args = ("change-triage", "--task", TASK, "--title", "Missing task",
                "--priority", "P1", "--demand-source", "machine-signal",
                "--acceptance", "Witness", "--depends-on", "FIX-910", "--files", "src/x.py")
        for _ in range(2):  # First intake and an immutable replay report the same limitation.
            code, result = _run(tracker, *args)
            assert code == 0, result
            remedy = result["task_row_remedy"]
            assert "当前任务表使用「需求来源」列" in remedy and "提供「依赖」列" in remedy
            assert "--depends-on" not in remedy

    def test_one_step_requires_all_exits_and_replays_one_receipt(self):
        tracker = self._tracker()
        root = tracker.parents[1]
        before = tracker.read_bytes().replace(
            b"\r\n\r\n## " + "版本规划".encode(),
            f"\r\n| P1 | {TASK} | Current | — | {EXAMPLE_VERSION} | Acceptance | 🔄 进行中 |\r\n\r\n## 版本规划".encode())
        tracker.write_bytes(before)
        _start(root, "first")
        _start(root, "second")
        loop_workflow.verify_command(root, "first")
        close = ("task-row-update", "--task", TASK, "--to", "completed", "--operation-id", OPERATION)
        code, refusal = _run(tracker, *close)
        assert code == 3 and "all registered work units" in refusal["result"]["detail"]
        assert tracker.read_bytes() == before
        loop_workflow.verify_command(root, "second")
        code, status = _run(tracker, "loop", "status", "--unit", "first")
        assert code == 0 and f"task-row-update --task {TASK} --to completed" in status["next_action"]
        code, bootstrap = _run(tracker, "governance-bootstrap", "--format", "json")
        assert code == 0 and any(f"task-row-update --task {TASK} --to completed" in action
                                 for action in bootstrap["next_actions"])
        preview = _run(tracker, *close, "--dry-run")[1]
        assert preview["preview"]["transition_chain"] == ["dev", "review", "approved", "completed"]
        code, conflict = _run(tracker, *close, "--expected-revision", "1", "--dry-run")
        assert code == 4 and conflict["refusal"]["code"] == "revision_conflict"
        assert not conflict["would_execute"] and tracker.read_bytes() == before
        real_replace = writer._atomic_write

        def interrupt(target, contents):
            if target == tracker:
                raise OSError("injected failure before replacing the tracker")
            real_replace(target, contents)

        with mock.patch.object(writer, "_atomic_write", interrupt):
            attempt = writer.execute_update(target=tracker, task_id=TASK, from_state=None, to_state="completed",
                                            reason="Reconcile task row with certified work-unit exits",
                                            operation_id=OPERATION, project_root=root)
            assert attempt.code == "manual_intervention"
            assert tracker.read_bytes() == before
            assert not tracker.with_suffix(".md.ops.jsonl").exists()

        _run_guard(tracker)
        assert _run(tracker, *close)[0] == 0
        receipt = _receipt(tracker)
        assert receipt["transition_chain"] == ["dev", "review", "approved", "completed"]
        _receipt_matches(tracker, receipt)
        assert not _run_guard(tracker)["row_families"]["issues"]
        assert _run(tracker, *close)[1]["result"]["detail"].startswith("replay of operation")
        assert len(tracker.with_suffix(".md.ops.jsonl").read_text(encoding="utf-8").splitlines()) == 1
        assert "task_row_reconciliation" not in _run(tracker, "loop", "status", "--unit", "first")[1]

    def test_recovery_preserves_tracker_and_existing_ledger_exactly(self):
        for action, interruption in product(("create", "complete"), ("before_receipt", "before_cleanup", "before_local_cleanup")):
            with self.subTest(action=action, interruption=interruption), tempfile.TemporaryDirectory() as directory:
                tracker = _make_tracker(Path(directory))
                import argparse

                args, different_payload, execute, setup_parser = _pending_operation(tracker, action)
                ledger = tracker.with_suffix(".md.ops.jsonl")
                intent = writer._pending_row_intent(tracker)
                reservation = writer._pending_ledger_intent(ledger)
                prefix = (json.dumps({"record_kind": "task_row_update", "operation_id": "op-" + "3" * 32}) + "\r\n").encode()
                ledger.write_bytes(prefix)
                parser = argparse.ArgumentParser()
                setup_parser(parser)
                request = parser.parse_args([*args[1:], "--operation-id", OPERATION])
                request.project_root = str(tracker.parents[1])
                atomic_write = writer._atomic_write
                unlink = Path.unlink

                def before_receipt(path, content):
                    if path == ledger:
                        raise OSError("injected failure before the prepared receipt")
                    atomic_write(path, content)

                def before_cleanup(path, *args, **kwargs):
                    if path == (intent if interruption == "before_local_cleanup" else reservation):
                        raise OSError("injected failure removing the completed intent")
                    return unlink(path, *args, **kwargs)

                output = io.StringIO()
                with redirect_stdout(output), ExitStack() as interrupted:
                    if interruption == "before_receipt":
                        interrupted.enter_context(mock.patch.object(writer, "_atomic_write", before_receipt))
                    else:
                        interrupted.enter_context(mock.patch.object(Path, "unlink", before_cleanup))
                    assert execute(request) == 6
                assert "retry operation" in output.getvalue()
                wrote = tracker.read_bytes()
                prepared = intent.read_bytes()
                if interruption == "before_local_cleanup":
                    assert not reservation.exists()
                else:
                    assert reservation.read_bytes() == prepared
                receipt_before_retry = ledger.read_bytes()
                assert (receipt_before_retry == prefix) == (interruption == "before_receipt")
                assert OPERATION.encode() in wrote and OPERATION.encode() in prepared

                code, mismatch = _run(tracker, *args, *different_payload, "--operation-id", OPERATION)
                assert code == 4 and mismatch["result"]["code"] == "operation_id_conflict"
                code, other = _run(tracker, *args, "--operation-id", OTHER_OPERATION)
                assert code == 6 and OPERATION in other["result"]["detail"]
                other_table = _second_table(tracker)
                other_before = other_table.read_bytes()
                code, blocked = _run(tracker, *_legacy_args(other_table, ledger, op=OPERATION))
                expected = "different task table" if interruption == "before_local_cleanup" else "pending operation ID"
                assert code == 4 and expected in blocked["result"]["detail"]
                assert other_table.read_bytes() == other_before
                if interruption != "before_local_cleanup":
                    assert reservation.read_bytes() == prepared
                code, preview = _run(tracker, *args, "--operation-id", OPERATION, "--dry-run")
                assert code == 0 and preview["writes_performed"] == 0 and not preview["lock_acquired"]
                assert (tracker.read_bytes(), ledger.read_bytes(), intent.read_bytes()) == (wrote, receipt_before_retry, prepared)

                edited = wrote + b"\r\nUnrelated manual edit\r\n"
                tracker.write_bytes(edited)
                code, refused = _run(tracker, *args, "--operation-id", OPERATION)
                assert code == 6 and "unexpected tracker revision" in refused["result"]["detail"]
                assert (tracker.read_bytes(), ledger.read_bytes(), intent.read_bytes()) == (edited, receipt_before_retry, prepared)

                tracker.write_bytes(wrote)
                assert _run(tracker, *args, "--operation-id", OPERATION)[0] == 0
                assert not intent.exists() and not reservation.exists() and tracker.read_bytes() == wrote
                appended = ledger.read_bytes()
                assert appended.startswith(prefix) and appended.count(OPERATION.encode()) == 1
                assert _run(tracker, *args, "--operation-id", OPERATION)[0] == 0
                assert ledger.read_bytes() == appended

    def test_half_prepared_reservation_yields_only_under_proven_no_effect(self):
        for action, failure_at in product(("create", "complete"), ("reservation", "local_intent", "changed_tracker")):
            with self.subTest(action=action, failure_at=failure_at), tempfile.TemporaryDirectory() as directory:
                tracker = _make_tracker(Path(directory))
                import argparse

                args, _, execute, setup_parser = _pending_operation(tracker, action)
                if failure_at == "changed_tracker":
                    tracker.write_bytes(tracker.read_bytes().replace("已完成".encode(), b"triaged"))
                before = tracker.read_bytes()
                ledger = writer._ledger_path_for(tracker)
                original_ledger = b'{"record_kind":"task_row_update","operation_id":"op-33333333333333333333333333333333"}\r\n'
                ledger.write_bytes(original_ledger)
                intent = writer._pending_row_intent(tracker)
                reservation = writer._pending_ledger_intent(ledger)
                fault_path = reservation if failure_at == "reservation" else intent
                parser = argparse.ArgumentParser()
                setup_parser(parser)
                request = parser.parse_args([*args[1:], "--operation-id", OPERATION])
                request.project_root = str(tracker.parents[1])
                atomic_write = writer._atomic_write

                def fail_prepare(path, data):
                    if path == fault_path:
                        raise OSError("injected prepare failure")
                    atomic_write(path, data)

                output = io.StringIO()
                with redirect_stdout(output), ExitStack() as interrupted:
                    interrupted.enter_context(mock.patch.object(writer, "_atomic_write", fail_prepare))
                    assert execute(request) == 6
                assert not intent.exists() and tracker.read_bytes() == before and ledger.read_bytes() == original_ledger
                assert "injected prepare failure" in output.getvalue()

                if failure_at == "reservation":
                    assert not reservation.exists()
                else:
                    prepared = reservation.read_bytes()
                    other = _second_table(tracker)
                    other_before = other.read_bytes()
                    code, refused = _run(tracker, *_legacy_args(other, ledger, op=OPERATION))
                    assert code == 4 and "pending operation ID" in refused["result"]["detail"]
                    assert other.read_bytes() == other_before and ledger.read_bytes() == original_ledger
                    assert reservation.read_bytes() == prepared

                if failure_at == "changed_tracker":
                    alternative = tracker.with_name("different.ops.jsonl")
                    assert _run(tracker, *_legacy_args(tracker, alternative, task="FIX-910"))[0] == 0
                    changed, alternative_receipt = tracker.read_bytes(), alternative.read_bytes()
                    assert changed != before and OTHER_OPERATION.encode() in changed
                    code, preview = _run(tracker, *args, "--operation-id", OPERATION, "--dry-run")
                    assert code == 4 and "would release" in preview["refusal"]["detail"]
                    assert not preview["lock_acquired"] and reservation.read_bytes() == prepared
                    code, refused = _run(tracker, *args, "--operation-id", OPERATION)
                    assert code == 4 and "released the unapplied reservation" in refused["result"]["detail"]
                    assert tracker.read_bytes() == changed and ledger.read_bytes() == original_ledger
                    assert alternative.read_bytes() == alternative_receipt
                    assert not intent.exists() and not reservation.exists()

                assert _run(tracker, *args, "--operation-id", OPERATION)[0] == 0
                assert not intent.exists() and not reservation.exists()
                final_ledger = ledger.read_bytes()
                assert final_ledger.startswith(original_ledger) and final_ledger.count(OPERATION.encode()) == 1

    def test_shared_ledger_serializes_real_cli_writers_in_both_orders(self):
        for first_phase in ("replace", "append"):
            with self.subTest(first_phase=first_phase), tempfile.TemporaryDirectory() as directory:
                tracker = _make_tracker(Path(directory))
                root = tracker.parents[1]
                ledger = tracker.with_suffix(".md.ops.jsonl")
                other = _second_table(tracker)
                # Both spellings resolve to the same file. The second table has its own table lock.
                shared_alias = ledger.parent / ".." / ledger.parent.name / ledger.name
                create = ("task-row-create", "--task", TASK, "--title", "New row", "--priority", "P1",
                          "--acceptance", "Witness", "--operation-id", OPERATION)
                legacy = _legacy_args(other, shared_alias)
                first_args, other_args = (create, legacy) if first_phase == "replace" else (legacy, create)

                def start(phase, marker, argv):
                    return subprocess.Popen(
                        [sys.executable, "-I", "-X", "utf8", "-c", _INTERLEAVE_CLI, str(INFRA), str(ledger),
                         str(marker), str(release), phase, "--project-root", str(root), *argv],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")

                release, first_ready, other_waiting = (root / name for name in ("release", "first-ready", "other-waiting"))
                processes = []
                try:
                    first = start(first_phase, first_ready, first_args)
                    processes.append(first)
                    _wait_for_marker(first, first_ready)
                    second = start("lock", other_waiting, other_args)
                    processes.append(second)
                    _wait_for_marker(second, other_waiting)
                    assert first.poll() is None and second.poll() is None
                    release.touch()
                    for process in processes:
                        output, error = process.communicate(timeout=15)
                        assert process.returncode == 0, (output, error)
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.kill()
                            process.communicate(timeout=10)
                receipts = writer._read_receipts(ledger, strict_read=True)
                assert len(receipts) == 2 and {entry["operation_id"] for entry in receipts} == {OPERATION, OTHER_OPERATION}
                _receipt_matches(tracker, next(entry for entry in receipts if entry["operation_id"] == OPERATION))
                assert OTHER_OPERATION.encode() in other.read_bytes()

    def test_shared_ledger_rejects_exact_payload_id_reuse_and_table_aliases(self):
        tracker = self._tracker()
        first, second = (_second_table(tracker), tracker.with_name("third-table.md"))
        second.write_bytes(first.read_bytes())
        ledger = tracker.with_suffix(".md.ops.jsonl")
        assert _run(tracker, *_legacy_args(first, ledger))[0] == 0
        second_before = second.read_bytes()
        code, result = _run(tracker, *_legacy_args(second, ledger))
        assert code == 4 and "different task table" in result["result"]["detail"]
        assert len(writer._read_receipts(ledger, strict_read=True)) == 1
        assert second.read_bytes() == second_before

        first_before = first.read_bytes()
        states = {p.name: p.read_bytes() for p in tracker.parent.iterdir() if p.is_file()}
        alias = first.parent / ".." / first.parent.name / first.name
        code, preview = _run(tracker, *_legacy_args(first, alias), "--dry-run")
        assert code == 3 and preview["writes_performed"] == 0 and not preview["lock_acquired"]
        assert {p.name: p.read_bytes() for p in tracker.parent.iterdir() if p.is_file()} == states
        with ThreadPoolExecutor(max_workers=2) as executor:
            left = executor.submit(_run, tracker, *_legacy_args(first, second, op=OPERATION))
            right = executor.submit(_run, tracker, *_legacy_args(second, first, op=OPERATION))
            for outcome in (left.result(), right.result()):
                assert outcome[0] == 3 and "task table" in outcome[1]["result"]["detail"]
        assert first.read_bytes() == first_before and second.read_bytes() == second_before
