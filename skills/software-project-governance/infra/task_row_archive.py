"""Prepared, recoverable moves between the task tracker and a single-row volume."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re

from archive_indexing import _extract_single_task_archive, render_index_markdown
from archive_migration_engine import _build_archive_header, _render_archive_file_text
from archive_parsing import compose_task_archive_lines, rewrite_hot_tracker_lines
from contracts import new_operation_id, require_operation_id
from governance_archive_data import GovernanceDataSource
import task_row_update as writer
from task_row_mutations import active_task_table_spans
from task_priority import (
    _split_row,
    parse_archive_index_completed_ids,
    read_task_state,
    task_row_is_completed,
    task_row_layout,
)


_TASK = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PENDING = {"archive_pending", "undo_pending"}
_PHASES = _PENDING | {"archived", "undone"}


class ArchiveRowError(ValueError):
    """Report a conflict without discarding either source of task data."""


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_optional(path):
    try:
        return writer._read_file_text(path)
    except FileNotFoundError:
        return None


def _revision(path):
    text = _read_optional(path)
    return None if text is None else _sha(text)


def _journal_directory(project):
    return project / ".governance" / "archive" / "task-row-operations"


def pending_archive_row_path(project):
    """The single pending intent that fences companion tracker writers."""
    return writer._pending_archive_row_path(Path(project) / ".governance" / "plan-tracker.md")


def _archive_path(project, operation_id):
    require_operation_id("operation_id", operation_id)
    return project / ".governance" / "archive" / "tasks" / f"task-row-{operation_id}.md"


def _check_owned_paths(project, paths):
    for path in paths:
        if not path.resolve().is_relative_to(project) or path.is_symlink():
            raise ArchiveRowError(f"archive-row path must remain inside its project: {path}")


def _read_journals(project):
    directory = _journal_directory(project)
    _check_owned_paths(project, (directory,))
    journals = {}
    pending = pending_archive_row_path(project)
    paths = sorted(directory.glob("op-*.json"))
    if os.path.lexists(pending):
        paths.append(pending)
    for path in paths:
        _check_owned_paths(project, (path,))
        data = json.loads(writer._read_file_text(path))
        operation_id = data.get("operation_id") if isinstance(data, dict) else None
        if (not isinstance(operation_id, str) or data.get("schema") != "archive-row/1"
                or data.get("phase") not in (_PENDING if path == pending else _PHASES - _PENDING)
                or (path != pending and operation_id != path.stem)
                or data.get("archive_file") != f"archive/tasks/task-row-{operation_id}.md"
                or not _valid_transaction(data.get("archive_tx"))
                or not isinstance(data.get("task"), str) or not _TASK.fullmatch(data["task"])
                or not isinstance(data.get("row"), str) or "\n" in data["row"]
                or not isinstance(data.get("header"), list)
                or not isinstance(data.get("table_headings"), list)
                or not all(isinstance(heading, str) for heading in data["table_headings"])
                or type(data.get("line")) is not int or data["line"] < 0
                or not isinstance(data.get("volume"), str)
                or _sha(data["volume"]) != data.get("archive_sha256")
                or (data["phase"] in {"undo_pending", "undone"} and not _valid_transaction(data.get("undo_tx")))):
            raise ArchiveRowError(f"unusable archive-row journal: {path.name}")
        require_operation_id("journal operation_id", operation_id)
        journals[operation_id] = data
    return journals


def _valid_transaction(transaction):
    required = {"hot_before", "hot_after", "index_before", "other_volumes_projection"}
    if not isinstance(transaction, dict) or not required <= transaction.keys():
        return False
    return all(isinstance(transaction.get(key), str) and _DIGEST.fullmatch(transaction[key])
               for key in ("hot_before", "hot_after", "other_volumes_projection")) and all(
        transaction.get(key) is None or
        isinstance(transaction[key], str) and _DIGEST.fullmatch(transaction[key])
        for key in ("index_before", "index_after"))


def require_no_pending(project):
    """Fence batch task mutations while a native row move needs reconciliation."""
    path = pending_archive_row_path(project)
    if not os.path.lexists(path):
        return
    _check_owned_paths(Path(project), (path,))
    pending = json.loads(writer._read_file_text(path))
    operation_id = pending.get("operation_id") if isinstance(pending, dict) else None
    require_operation_id("pending archive operation ID", operation_id)
    raise ArchiveRowError(f"resume pending archive-row operation {operation_id} before task-table changes")


def _save(project, journal):
    pending = pending_archive_row_path(project)
    directory = _journal_directory(project)
    directory.mkdir(parents=True, exist_ok=True)
    is_pending = journal["phase"] in _PENDING
    path = pending if is_pending else directory / f"{journal['operation_id']}.json"
    _check_owned_paths(project, (path,))
    writer._atomic_write(path, json.dumps(journal, ensure_ascii=False, indent=2) + "\n")
    if not is_pending:
        _unlink_durable(pending)


def _active_spans(text):
    try:
        return active_task_table_spans(text)
    except ValueError as exc:
        raise ArchiveRowError(str(exc)) from exc


def _validate_row(project, target, task, text):
    index, raw, column = writer._locate_row_with_column(text, task)
    lines, spans = _active_spans(text)
    header = next((header for header, start, tail in spans if start <= index < tail), None)
    layout = task_row_layout(text).get(index)
    if header is None or column is None or not (layout and layout["declared"]):
        raise ArchiveRowError(f"{task}: no unambiguous, declared row in the active task table")
    cells = writer._raw_cells(raw)[1]
    state = read_task_state(cells[column])
    anchor = writer.row_operation_id(cells[column])
    if anchor is None:
        raise ArchiveRowError(
            f"{task}: task row lacks a writer anchor; use task-row-update --task {task} --anchor "
            "--state <state> --basis <evidence> where applicable")
    if state not in {"completed", "committed"}:
        raise ArchiveRowError(f"{task}: task row is not complete; close the work unit and task row first")
    _validate_writer_receipt(project, target, task, state, raw, anchor)

    from checks.loop_receipts import require_task_exit
    from loop_workflow import _payload, runtime_path

    units = [unit for unit in _payload(runtime_path(project))["flow_units"] if unit["task_id"] == task]
    if units:
        if any(unit["runtime_status"] != "completed" for unit in units):
            raise ArchiveRowError(f"{task}: cannot archive a task with unfinished work units")
        require_task_exit(project, task)
    return lines, header, index, raw


def _validate_writer_receipt(project, target, task, state, raw, anchor):
    ledger = writer._ledger_path_for(target)
    matches = [row for row in writer._read_receipts(ledger, strict_read=True)
               if row.get("operation_id") == anchor]
    if len(matches) > 1:
        raise ArchiveRowError(f"{task}: the writer ledger has duplicate receipts for {anchor}")
    if not matches:
        raise ArchiveRowError(f"{task}: the task row and terminal writer receipt do not match")
    receipt, = matches
    if "target_file" in receipt:
        recorded = receipt["target_file"]
        if not isinstance(recorded, str) or not recorded.strip():
            raise ArchiveRowError(f"{task}: the writer receipt has an invalid target_file")
        recorded = Path(recorded.replace("\\", "/"))
        if not recorded.is_absolute():
            # Older default-ledger receipts address the project or its tracker by name.
            base = target.parent if recorded == Path(target.name) else project
            recorded = base / recorded
        if recorded.resolve() != target.resolve():
            raise ArchiveRowError(f"{task}: the writer receipt belongs to a different task table")
    # Older default-ledger records may lack target_file. The same task, state
    # and full row digest are still required, with one matching operation only.
    if (receipt.get("task_id") != task or receipt.get("to_state") != state
            or receipt.get("row_after_sha256") != writer.row_sha256(raw)):
        raise ArchiveRowError(f"{task}: the task row and terminal writer receipt do not match")


def _neighbor(lines, index):
    return lines[index] if 0 <= index < len(lines) else None


def _table_headings(lines, header):
    headings = {}
    for line in lines[:header]:
        match = re.fullmatch(r"(#{1,6})\s+(.+)", line.strip())
        if match:
            level = len(match.group(1))
            headings = {depth: text for depth, text in headings.items() if depth < level}
            if level >= 3:
                headings[level] = match.group(2)
    return list(headings.values())


def _other_volumes_projection(render_index, volume_path):
    text, _ = render_index(exclude_task_volume=volume_path)
    return _sha(text)


def _plan_revision(before, after, index_path, render_index, volume_path):
    return {"hot_before": _sha(before), "hot_after": _sha(after),
            "index_before": _revision(index_path),
            "other_volumes_projection": _other_volumes_projection(render_index, volume_path)}


def _prepare_archive(project, target, index_path, render_index, text, task, version, operation_id):
    volume_path = _archive_path(project, operation_id)
    _check_owned_paths(project, (volume_path,))
    lines, header, index, raw = _validate_row(project, target, task, text)
    _require_no_cold_duplicate(project, target, task, volume_path)
    if _revision(volume_path) is not None:
        raise ArchiveRowError(f"archive file already exists: {volume_path.name}")
    headers = _split_row(lines[header])
    if version is None and "目标版本" in headers:
        version_cell = writer._raw_cells(raw)[1][headers.index("目标版本")].strip().strip("`*")
    else:
        version_cell = version or ""
    group = version_cell if _VERSION.fullmatch(version_cell) else ""
    body = compose_task_archive_lines([], [(group, lines[index])], table_header=lines[header:header + 2])
    display_version = group or "未版本化"
    doc_header = _build_archive_header(display_version, display_version, "tasks", 1,
                                       scope=f"plan-tracker.md 单行任务 {task}")
    volume = _render_archive_file_text(doc_header, body)
    entries = _extract_single_task_archive(volume)
    if len(entries) != 1 or entries[0][0] != task or not task_row_is_completed(entries[0][1]):
        raise ArchiveRowError("the generated archive does not preserve the completed task row")
    archive_file = f"archive/tasks/{volume_path.name}"
    preview_index = render_index_markdown(
        [{"id": task, "status": "已完成", "version": entries[0][2], "file": archive_file}],
        [], [], [], [], [])
    if task not in parse_archive_index_completed_ids("\n".join(preview_index)):
        raise ArchiveRowError("the archive index reader cannot prove this task completed")
    after = "\n".join(rewrite_hot_tracker_lines(
        lines, [(index, raw, task, group)], [], group, group, mark_version_headers=False))
    return {
        "schema": "archive-row/1", "phase": "archive_pending", "operation_id": operation_id,
        "task": task, "requested_version": version, "version": group,
        "archive_file": archive_file, "archive_sha256": _sha(volume),
        "volume": volume, "row": lines[index], "header": headers, "line": index,
        "table_headings": _table_headings(lines, header),
        "previous": _neighbor(lines, index - 1), "next": _neighbor(lines, index + 1),
        "archive_tx": _plan_revision(text, after, index_path, render_index, volume_path),
    }


def _require_no_cold_duplicate(project, target, task, volume_path):
    source = GovernanceDataSource(target.parent)
    for cold in volume_path.parent.glob("*.md"):
        if cold != volume_path:
            _check_owned_paths(project, (cold,))
            if any(entry["id"] == task for entry in source._extract_task_ids(cold)):
                raise ArchiveRowError(f"{task}: another archive volume already contains this task: {cold.name}")


def _undo_position(text, journal):
    if writer._locate_task_row_hits(text, journal["task"]):
        raise ArchiveRowError(f"{journal['task']}: a task row already exists in the hot tracker")
    lines, spans = _active_spans(text)
    matches = [(start, tail) for header, start, tail in spans
               if _split_row(lines[header]) == journal["header"]
               and _table_headings(lines, header) == journal["table_headings"]]
    if not matches:
        raise ArchiveRowError("the original task table changed columns or heading")
    locations = [position for start, tail in matches for position in range(start, tail + 1)
                 if _neighbor(lines, position - 1) == journal["previous"]
                 and _neighbor(lines, position) == journal["next"]]
    original = journal["line"]
    if len(locations) == 1:
        position, = locations
        return position, "original position" if position == original else "original neighbors"
    if len(matches) != 1:
        raise ArchiveRowError("the original task table is ambiguous after edits")
    (_, tail), = matches
    return tail, "active task table end (original neighbors changed)"


def _prepare_undo(project, target, text, index_path, render_index, volume_path, journal):
    if _revision(volume_path) != journal["archive_sha256"]:
        raise ArchiveRowError(f"archive file changed or is missing: {volume_path.name}")
    _require_no_cold_duplicate(project, target, journal["task"], volume_path)
    position, placement = _undo_position(text, journal)
    restored = _restore_text(text, journal, position)
    journal["undo_tx"] = {**_plan_revision(text, restored, index_path, render_index, volume_path),
                          "position": position, "placement": placement}
    journal["phase"] = "undo_pending"


def _restore_text(text, journal, position):
    lines = text.split("\n")
    lines.insert(position, journal["row"])
    return "\n".join(lines)


def _check_revision(actual, expected, description):
    if actual not in expected:
        raise ArchiveRowError(f"{description} changed during the pending operation; preserve both copies")


def _unlink_durable(path):
    path.unlink()
    try:
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass  # Directory fsync is unavailable on some filesystems.


def _apply_index(project, index_path, render_index, journal, transaction, *, expect_completed):
    index_text, _metadata = render_index()
    if (journal["task"] in parse_archive_index_completed_ids(index_text)) != expect_completed:
        raise ArchiveRowError("the rebuilt archive index would disagree with this task move")
    if os.linesep != "\n":
        index_text = index_text.replace("\n", os.linesep)
    desired = _sha(index_text)
    current = _revision(index_path)
    _check_revision(current, (transaction["index_before"], transaction.get("index_after", desired)),
                    "archive index")
    if "index_after" not in transaction:
        if current != transaction["index_before"]:
            raise ArchiveRowError("archive index was changed before its pending revision was recorded")
        transaction["index_after"] = desired
        _save(project, journal)
    elif desired != transaction["index_after"]:
        raise ArchiveRowError("archive files now project a different index; preserve both copies")
    if current != desired:
        writer._atomic_write(index_path, index_text)
    _check_revision(_revision(index_path), (desired,), "archive index")


def _inspect_pending(project, target, index_path, volume_path, text, render_index, journal):
    undo = journal["phase"] == "undo_pending"
    transaction = journal["undo_tx"] if undo else journal["archive_tx"]
    observed = _sha(text)
    _check_revision(observed, (transaction["hot_before"], transaction["hot_after"]), "task tracker")
    _check_revision(_revision(index_path),
                    (transaction["index_before"], transaction.get("index_after", transaction["index_before"])),
                    "archive index")
    _check_revision(_other_volumes_projection(render_index, volume_path),
                    (transaction["other_volumes_projection"],), "archive volume projection")
    archive_revision = _revision(volume_path)
    expected_archive = journal["archive_sha256"]
    _check_revision(archive_revision, (None, expected_archive), "archive file")
    _require_no_cold_duplicate(project, target, journal["task"], volume_path)
    if undo and observed == transaction["hot_before"]:
        _check_revision(archive_revision, (expected_archive,), "archive file")
    if not undo:
        if archive_revision is None:
            _check_revision(observed, (transaction["hot_before"],), "task tracker")
        if observed == transaction["hot_before"]:
            _validate_row(project, target, journal["task"], text)
    return transaction, observed, archive_revision


def _apply_pending(project, target, index_path, volume_path, text, render_index, journal):
    undo = journal["phase"] == "undo_pending"
    transaction, observed, archive_revision = _inspect_pending(
        project, target, index_path, volume_path, text, render_index, journal)
    expected_archive = journal["archive_sha256"]
    if undo:
        if observed == transaction["hot_before"]:
            restored = _restore_text(text, journal, transaction["position"])
            _check_revision(_sha(restored), (transaction["hot_after"],), "planned tracker")
            _check_revision(_revision(target), (observed,), "task tracker")
            writer._atomic_write(target, restored)
        if archive_revision == expected_archive:
            _check_revision(_revision(target), (transaction["hot_after"],), "task tracker")
            _check_revision(_revision(volume_path), (expected_archive,), "archive file")
            _unlink_durable(volume_path)
        _apply_index(project, index_path, render_index, journal, transaction, expect_completed=False)
    else:
        if archive_revision is None:
            volume_path.parent.mkdir(parents=True, exist_ok=True)
            writer._atomic_write(volume_path, journal["volume"])
        _check_revision(_revision(volume_path), (expected_archive,), "archive file")
        _apply_index(project, index_path, render_index, journal, transaction, expect_completed=True)
        if observed == transaction["hot_before"]:
            lines = text.split("\n")
            position = journal["line"]
            if lines[position] != journal["row"]:
                raise ArchiveRowError("the task row no longer matches the prepared archive")
            del lines[position]
            after = "\n".join(lines)
            _check_revision(_sha(after), (transaction["hot_after"],), "planned tracker")
            _check_revision(_revision(target), (observed,), "task tracker")
            writer._atomic_write(target, after)
    _check_revision(_revision(target), (transaction["hot_after"],), "task tracker")
    _check_revision(_revision(volume_path), (None if undo else expected_archive,), "archive file")
    journal["phase"] = "undone" if undo else "archived"
    _save(project, journal)


def _result(journal, *, undo, dry_run):
    prefix = "Dry-run: would " if dry_run else ""
    verb = ("restore" if undo else "archive") if dry_run else ("Restored" if undo else "Archived")
    location = journal["undo_tx"]["placement"] if undo else (journal["version"] or "未版本化归档任务")
    detail = f"{prefix}{verb} {journal['task']} ({location})."
    return {"operation_id": journal["operation_id"], "archive_file": journal["archive_file"],
            "details": detail}


def archive_row(project, *, render_index, task=None, version=None, operation_id=None, undo=False, dry_run=False):
    """Plan, resume or reverse a single bounded, journaled task-row move."""
    if undo:
        if task is not None or operation_id is None or version is not None:
            raise ArchiveRowError("--undo requires --operation-id and does not accept --task or --version")
    elif task is None or not _TASK.fullmatch(task) or (version is not None and not _VERSION.fullmatch(version)):
        raise ArchiveRowError("--task must be a task ID and --version must be X.Y.Z")
    if operation_id is not None:
        require_operation_id("operation_id", operation_id)

    project = Path(project).resolve()
    from loop_workflow import runtime_path

    target = project / ".governance" / "plan-tracker.md"
    index_path = target.parent / "archive" / "index.md"
    ledger = writer._ledger_path_for(target)
    runtime = runtime_path(project)
    _check_owned_paths(project, (runtime, target, index_path, ledger))
    ledger = writer._canonical_receipt_ledger(target, ledger)
    try:
        with ExitStack() as locks:
            if not dry_run:
                for path in (runtime, target, ledger, index_path):
                    locks.enter_context(writer._write_lock(path))
            result = _run(project, target, index_path, render_index, task, version,
                          operation_id, undo=undo, dry_run=dry_run)
    except writer.LockContention as exc:
        raise ArchiveRowError(f"task archive write lock is busy; retry: {exc}") from exc
    if not dry_run and not undo:
        task_id = task
        if not task_id:
            journal = _read_journals(project).get(result.get("operation_id"))
            task_id = journal.get("task") if isinstance(journal, dict) else None
        if task_id:
            _seal_receipts_into_result(result, project / ".governance", task_id)
    return result


def _seal_receipts_into_result(result, governance_dir, task_id):
    """D11b/B5: single-row archive action also seals the task's receipts."""
    try:
        from receipt_sealing import seal_archived_task_receipts
        sealed = seal_archived_task_receipts(governance_dir, [task_id])
        result["receipts_sealed"] = sealed.get("sealed", 0)
    except Exception as exc:  # noqa: BLE001 — archive already landed
        result["receipts_sealed"] = 0
        result["receipts_seal_error"] = str(exc)


def _require_no_pending_mutation(target):
    ledger = writer._canonical_receipt_ledger(target, writer._ledger_path_for(target))
    if any(os.path.lexists(path) for path in (
        writer._pending_row_intent(target), writer._pending_ledger_intent(ledger)
    )):
        raise ArchiveRowError("retry the prepared task-row-create or task-row-update first")


def _run(project, target, index_path, render_index, task, version, operation_id, *, undo, dry_run):
    text = writer._read_file_text(target)
    _require_no_pending_mutation(target)
    journals = _read_journals(project)
    pending = [journal for journal in journals.values() if journal["phase"] in _PENDING]
    if len(pending) > 1:
        raise ArchiveRowError("more than one row archive is pending; preserve existing journals")
    if pending:
        previous, = pending
        if operation_id is None and not undo and previous["task"] == task and previous["phase"] == "archive_pending":
            operation_id = previous["operation_id"]
        if operation_id != previous["operation_id"]:
            raise ArchiveRowError(f"resume pending archive-row operation {previous['operation_id']} first")
    if operation_id is None and not writer._locate_task_row_hits(text, task):
        replayable = [key for key, record in journals.items()
                      if record["task"] == task and record["requested_version"] == version
                      and record["phase"] == "archived"]
        if len(replayable) > 1:
            raise ArchiveRowError("more than one previous archive matches this task; use --operation-id")
        if replayable:
            operation_id = replayable[0]
    operation_id = operation_id or new_operation_id()
    volume_path = _archive_path(project, operation_id)
    _check_owned_paths(project, (volume_path,))
    journal = journals.get(operation_id)

    if undo:
        if journal is None or journal["phase"] == "archive_pending":
            raise ArchiveRowError("undo requires a completed archive operation")
        if journal["phase"] == "undone":
            return _result(journal, undo=True, dry_run=False)
        if journal["phase"] == "archived":
            _prepare_undo(project, target, text, index_path, render_index, volume_path, journal)
    elif journal is None:
        journal = _prepare_archive(project, target, index_path, render_index, text, task, version, operation_id)
    elif journal["task"] != task or journal["requested_version"] != version or journal["phase"] in {"undo_pending", "undone"}:
        raise ArchiveRowError("operation ID is already bound to a different or undone archive request")
    elif journal["phase"] == "archived":
        if (_revision(volume_path) != journal["archive_sha256"]
                or writer._locate_task_row_hits(text, journal["task"])):
            raise ArchiveRowError("archived task or its volume changed since this operation completed")
        return _result(journal, undo=False, dry_run=False)

    if dry_run:
        _inspect_pending(project, target, index_path, volume_path, text, render_index, journal)
    else:
        _save(project, journal)
        _apply_pending(project, target, index_path, volume_path, text, render_index, journal)
    return _result(journal, undo=undo, dry_run=dry_run)
