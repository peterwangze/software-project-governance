"""Create a plan-tracker row through the existing task-row write transaction."""

import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex


ACTIVE_TASK_COLUMNS = ("优先级", "ID", "事项", "依赖", "目标版本", "验收要求", "状态")
_LEGACY_COLUMNS = (*ACTIVE_TASK_COLUMNS[:3], "需求来源", *ACTIVE_TASK_COLUMNS[4:])
_TASK_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
DEFAULT_TASK_VERSION = "未规划版本"
_PRIORITIES = ("P0", "P1", "P2")
_CREATE_ACTION = "create"
_HEADING = "## 当前活跃事项"
_SEPARATOR = re.compile(r":?-{3,}:?")


def creation_command(task, *, title=None, priority=None, acceptance=None, version=None, depends_on=(), plan_text=None):
    """A copyable command when all required intake facts are available."""
    template = f"task-row-create --task {task} --title <事项> --priority <P0/P1/P2> --acceptance <验收要求>"
    if plan_text is not None and depends_on:
        try:
            columns, _ = _active_table(plan_text)
        except ValueError as exc:
            return f"请先修正活动任务表。{exc}。"
        if columns == _LEGACY_COLUMNS:
            return "当前任务表使用「需求来源」列。请先按模板提供「依赖」列，再运行 task-row-create 并保留已登记的依赖。"
    if not title or priority not in _PRIORITIES or not acceptance:
        return f"{template}（请替换占位符）"
    try:
        _cell_value("title", title)
        _cell_value("acceptance", acceptance)
        _version_value(version)
    except ValueError:
        return f"{template}（请替换占位符。事项和验收要求须为单行，且不能含竖线或控制字符。）"
    args = ["--task", task, "--title", title, "--priority", priority, "--acceptance", acceptance]
    if version and version != DEFAULT_TASK_VERSION:
        args.extend(("--version", version))
    if depends_on:
        args.extend(("--depends-on", ",".join(depends_on)))
    quote = (lambda value: "'" + value.replace("'", "''") + "'") if os.name == "nt" else shlex.quote
    return "task-row-create " + " ".join(item if i % 2 == 0 else quote(item) for i, item in enumerate(args))


def reconcile_tasks(plan_text, units):
    """Suggest a closure only when all units passed and the live row can move."""
    from change_triage import _live_completion_rows, units_completed_task_ids
    from task_priority import read_task_state

    completed = units_completed_task_ids(units)
    if not completed or not plan_text:
        return {}
    rows = _live_completion_rows(plan_text)
    return {
        task: f"task-row-update --task {task} --to completed"
        for task in sorted(completed & rows.keys())
        if not rows[task][0] and read_task_state(rows[task][1]) in
        {"triaged", "dev", "review", "approved", "blocked"}
    }


def _plan_text(root):
    path = Path(root) / ".governance" / "plan-tracker.md"
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def start_task_row_hints(root, result, task):
    from task_priority import read_task_rows

    text = _plan_text(root)
    if text and not any(row.task_id == task for row in read_task_rows(text).rows):
        return {**result, "task_row_missing": True, "task_row_remedy": creation_command(task)}
    return result


def status_task_row_hints(root, result, units):
    hints = reconcile_tasks(_plan_text(root), units)
    if "units" in result and hints:
        return {**result, "task_row_reconciliation": hints}
    if (task := result.get("task_id")) in hints:
        command = hints[task]
        return {**result, "task_row_reconciliation": command,
                "next_action": result["next_action"] + f" 对齐任务行：{command}"}
    return result


def active_task_table_spans(text, *, creation=False):
    """Return contiguous task tables under the active section, in document order."""
    from task_priority import _iter_task_table_rows_text, _split_row

    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines) if line.strip() == _HEADING]
    if len(starts) != 1:
        raise ValueError(f"expected one {_HEADING!r} section in plan-tracker.md")
    start = starts[0] + 1
    end = next((i for i in range(start, len(lines))
                if lines[i].lstrip().startswith(("# ", "## "))), len(lines))
    recognized = []
    for _ in _iter_task_table_rows_text("\n".join(lines[start:end]), on_header=recognized.append):
        pass
    accepted = {ACTIVE_TASK_COLUMNS, _LEGACY_COLUMNS} if creation else {tuple(columns) for columns in recognized}
    headers = [
        index for index in range(start, end)
        if lines[index].lstrip().startswith("|") and tuple(_split_row(lines[index])) in accepted
    ]
    if not headers:
        shape = "supported seven-column task table" if creation else "supported task table"
        raise ValueError(f"{_HEADING} has no {shape}")
    spans = []
    # Creation always belongs to the first canonical table. Supplementary
    # tables under separate headings can retain rows from earlier sessions.
    for header in headers[:1] if creation else headers:
        columns = _split_row(lines[header])
        separator = _split_row(lines[header + 1]) if header + 1 < end else []
        if len(separator) != len(columns) or not all(_SEPARATOR.fullmatch(cell) for cell in separator):
            if creation:
                raise ValueError(f"the active task table at line {header + 1} has no valid separator")
            continue
        data_start = header + 2
        position = data_start
        while (position < end and lines[position].lstrip().startswith("|")
               and _split_row(lines[position]) not in recognized):
            position += 1
        spans.append((header, data_start, position))
    if not spans:
        raise ValueError(f"{_HEADING} has no task table with a valid separator")
    return lines, spans


def _active_table(text):
    from task_priority import _split_row

    lines, ((header, _data_start, position),) = active_task_table_spans(text, creation=True)
    return tuple(_split_row(lines[header])), position


def _cell_value(option, value):
    from ledger_identifiers import find_forbidden_characters

    if (not value.strip() or "|" in value or len(value.splitlines()) != 1
            or any(find_forbidden_characters(value)) or any(ord(char) < 32 for char in value)):
        raise ValueError(f"--{option} must be a nonempty single Markdown cell without pipes or control characters")
    return value.strip()


def _version_value(value):
    version = DEFAULT_TASK_VERSION if value is None else _cell_value("version", value)
    if version != DEFAULT_TASK_VERSION and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("--version must be X.Y.Z or 未规划版本")
    return version


def _creation_request(args):
    """Normalize values before fingerprinting or validating world state."""
    task = args.task.strip()
    if not _TASK_ID.fullmatch(task):
        raise ValueError("--task must be an uppercase task ID, e.g. FIX-123")
    fields = {"title": _cell_value("title", args.title), "acceptance": _cell_value("acceptance", args.acceptance),
              "version": _version_value(args.version)}
    if args.priority not in _PRIORITIES:
        raise ValueError("--priority must be P0, P1 or P2")
    dependencies = tuple(dict.fromkeys(ref.strip() for value in args.depends_on for ref in value.split(",")))
    if any(not _TASK_ID.fullmatch(ref) or ref == task for ref in dependencies):
        raise ValueError("--depends-on requires other task IDs, separated by commas")
    return {**fields, "task": task, "priority": args.priority, "depends_on": dependencies}


def _create_candidate(text, project, target, request, operation_id):
    from change_triage import _archive_completion
    from task_priority import read_task_rows
    from task_row_update import STATE_CANONICAL_MARKERS

    errors = []
    _, archived = _archive_completion(project / ".governance", plan_path=target, archive_read_errors=errors)
    if errors:
        raise ValueError(f"cannot safely check archived task IDs: {errors}")
    known = {row.task_id for row in read_task_rows(text).rows} | set(archived)
    task_id = request["task"]
    if task_id in known:
        raise _TaskAlreadyExists(f"{task_id} already exists in the plan tracker or a completed task archive")
    if unknown := set(request["depends_on"]) - known:
        raise ValueError("--depends-on does not identify registered tasks: " + ", ".join(sorted(unknown)))
    cols, position = _active_table(text)
    if cols == _LEGACY_COLUMNS and request["depends_on"]:
        raise ValueError("the active table has a 需求来源 column instead of 依赖; declare a 依赖 column before specifying dependencies")
    status = f"{STATE_CANONICAL_MARKERS['triaged']} 〔{operation_id}〕"
    cells = (request["priority"], task_id, request["title"],
             ", ".join(request["depends_on"]) or "—", request["version"], request["acceptance"], status)
    return position, "| " + " | ".join(cells) + " |"


class _TaskAlreadyExists(ValueError):
    """A different command has already established the requested task ID."""


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_pending(path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(record, dict) or record.get("schema") != "task-row-intent/1":
        raise ValueError("unrecognized task-row pending intent")
    receipt = record.get("receipt")
    if not isinstance(receipt, dict):
        raise ValueError("pending task-row intent has no prepared receipt")
    if (receipt.get("action") not in ("create", "complete_chain")
            or receipt.get("record_kind") != "task_row_update"
            or not isinstance(record.get("ledger"), str)
            or not isinstance(receipt.get("target_file"), str)
            or not _TASK_ID.fullmatch(str(receipt.get("task_id")))
            or receipt.get("to_state") != ("triaged" if receipt["action"] == "create" else "completed")
            or not all(type(receipt.get(key)) is int for key in ("revision_before", "revision_after"))
            or not re.fullmatch(r"op-[0-9a-f]{32}", str(receipt.get("operation_id")))
            or not all(re.fullmatch(r"[0-9a-f]{64}", str(value)) for value in (
                record.get("before_sha256"), record.get("after_sha256"),
                receipt.get("input_fingerprint"), receipt.get("row_after_sha256")))):
        raise ValueError("pending task-row intent contains an invalid receipt")
    return record


def _pending_records(writer, target, ledger):
    # Reserve the shared operation ID before writing any target-local state.
    # After receipt publication remove the shared reservation first, so a
    # leftover target intent can only be reconciled against the exact effect.
    paths = (writer._pending_ledger_intent(ledger), writer._pending_row_intent(target))
    records = tuple(_read_pending(path) for path in paths)
    if records[0] is not None and records[1] is not None and records[0] != records[1]:
        raise ValueError("the task table and shared ledger have different pending operations")
    return paths, records, records[0] or records[1]


def _finalize_pending(writer, ledger, intents, text, receipt):
    """Verify the written row and publish its prepared receipt exactly once."""
    _, row, column = writer._locate_row_with_column(text, receipt["task_id"])
    state = writer.detect_row_state(row, status_column=column)
    if (state != receipt["to_state"] or writer.row_sha256(row) != receipt["row_after_sha256"]
            or writer.revision_of(text) != receipt["revision_after"]):
        raise ValueError("pending task-row intent does not match the written row")
    try:
        previous = writer._read_file_text(ledger)
    except FileNotFoundError:
        previous = ""
    existing = [entry for entry in writer._receipt_rows(previous)
                if entry.get("operation_id") == receipt["operation_id"]]
    if existing and existing != [receipt]:
        raise ValueError("the operation ledger disagrees with the pending task-row receipt")
    if not existing:
        line = json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n"
        separator = "\n" if previous and not previous.endswith("\n") else ""
        ledger.parent.mkdir(parents=True, exist_ok=True)
        writer._atomic_write(ledger, previous + separator + line)
    for intent in intents:
        intent.unlink(missing_ok=True)


def recover_pending(writer, *, target, ledger, text, operation_id, fingerprint, write):
    """Consume an exact interrupted request or stop without rebasing it."""
    applied = False
    try:
        paths, (_, target_intent), pending = _pending_records(writer, target, ledger)
        if pending is None:
            return None
        receipt = pending["receipt"]
        pending_id = receipt["operation_id"]
        if pending_id != operation_id:
            raise ValueError(f"retry pending task-row operation {pending_id} before starting {operation_id}")
        if receipt["input_fingerprint"] != fingerprint or Path(receipt["target_file"]).resolve() != target.resolve():
            return writer.WriterResult(operation_id=operation_id, code="operation_id_conflict",
                                       observed_revision=writer.revision_of(text),
                                       detail="the pending operation ID belongs to a different request or task table")
        if pending.get("ledger") != str(ledger.resolve()):
            raise ValueError(f"retry pending task-row operation {pending_id} with its original ledger path")
        observed = _digest(text)
        if observed == pending["before_sha256"] and writer.revision_of(text) == receipt.get("revision_before"):
            if any(row.get("operation_id") == operation_id for row in writer._read_receipts(ledger, strict_read=True)):
                raise ValueError("the ledger already contains the pending operation but the tracker was restored")
            return None  # The original preconditions will be checked again.
        actual_revision = writer.revision_of(text)
        if observed != pending["after_sha256"] or actual_revision != receipt.get("revision_after"):
            if target_intent is None and operation_id not in text and not any(
                row.get("operation_id") == operation_id for row in writer._read_receipts(ledger, strict_read=True)
            ):
                # A ledger-only prepare could not write the tracker. Another
                # ledger may legitimately have updated it before local prepare.
                if write:
                    paths[0].unlink()
                disposition = "released" if write else "would release"
                return writer.WriterResult(
                    operation_id=operation_id, code="revision_conflict", observed_revision=actual_revision,
                    detail=f"tracker changed before local prepare; {disposition} the unapplied reservation for {pending_id}")
            raise ValueError(f"pending operation {pending_id} found an unexpected tracker revision; preserve both files")
        if writer._replayable_result_face(receipt) is None:
            raise ValueError("invalid prepared task-row receipt result")
        applied = True
        if write:
            _finalize_pending(writer, ledger, paths, text, receipt)
        detail = (f"replay of operation {operation_id} (pending receipt reconciled; tracker unchanged)"
                  if write else f"retry operation {operation_id} to reconcile its pending receipt")
        return writer.WriterResult(operation_id=operation_id, code=writer.RESULT_OK, new_revision=actual_revision,
                                   execution="succeeded", detail=detail)
    except (OSError, ValueError) as exc:
        return writer.WriterResult(operation_id=operation_id, code="manual_intervention",
                                   execution="succeeded" if applied else None, detail=str(exc))


def commit_pending(writer, *, target, ledger, before, after, receipt):
    """Persist intent first and leave it for an exact replay on interruption."""
    operation_id = receipt["operation_id"]
    prepared = {
        "schema": "task-row-intent/1",
        "ledger": str(ledger.resolve()),
        "before_sha256": _digest(before),
        "after_sha256": _digest(after),
        "receipt": receipt,
    }
    applied = False
    try:
        paths, records, pending = _pending_records(writer, target, ledger)
        if pending is not None:
            original = pending["receipt"]
            if (prepared | {"receipt": dict(receipt, timestamp=original.get("timestamp"))}) != pending:
                raise ValueError(f"pending task-row operation {operation_id} revalidated to a different candidate")
            receipt = original
            prepared = pending
        pending_text = json.dumps(prepared, ensure_ascii=False, sort_keys=True) + "\n"
        for path, record in zip(paths, records):
            if record is None:
                writer._atomic_write(path, pending_text)
        if writer._read_file_text(target) != before:
            raise ValueError("tracker changed after the pending intent was prepared")
        writer._atomic_write(target, after)
        applied = True
        written = writer._read_file_text(target)
        if _digest(written) != prepared["after_sha256"]:
            raise ValueError("tracker changed before its pending receipt could be finalized")
        _finalize_pending(writer, ledger, paths, written, receipt)
    except (OSError, ValueError) as exc:
        return writer.WriterResult(
            operation_id=operation_id, code="manual_intervention", execution="succeeded" if applied else None,
            detail=f"{exc}; retry operation {operation_id} with the same request")
    return None


def _creation_receipt(writer, request, operation_id, fingerprint, observed, target):
    return {
        "record_kind": writer.RECEIPT_RECORD_KIND,
        "schema_version": writer.DEFAULT_SCHEMA_VERSION,
        "writer": writer.WRITER_ID,
        "action": _CREATE_ACTION,
        "operation_id": operation_id,
        "task_id": request["task"],
        "to_state": "triaged",
        "reason": "Create a governed plan-tracker row",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "target_file": str(target.resolve()),
        "revision_before": observed,
        "input_fingerprint": fingerprint,
        "evidence_refs": [],
        "writer_result": {"code": writer.RESULT_OK, "observed_revision": None, "execution": "succeeded"},
        "enforcement": "WARN",
    }


def _apply_creation(args, project, request, operation_id):
    import task_row_update as writer

    target = project / ".governance" / "plan-tracker.md"
    writer._project_owner(target, project)
    ledger = writer._ledger_path_for(target)
    fingerprint = writer.canonical_input_fingerprint(
        operation_id=operation_id, task_id=request["task"], from_state="", to_state="triaged",
        reason=json.dumps(request, sort_keys=True, ensure_ascii=False), evidence_refs=(),
        schema_version=writer.DEFAULT_SCHEMA_VERSION, action=_CREATE_ACTION,
    )
    preview = {"mode": "dry-run", "writes_performed": 0, "lock_acquired": False}
    with contextlib.ExitStack() as locks:
        if args.dry_run:
            if not target.is_file():
                raise ValueError(f"target file not found: {target}")
            writer._validate_ledger_role(writer._canonical_receipt_ledger(target, ledger))
            text = writer._read_file_text(target)
            result = writer._check_pending_row(target, ledger, text, operation_id, fingerprint, write=False)
            if result is None:
                text, observed, result = writer._check_replay_and_revision(
                    text, ledger, operation_id, fingerprint, args.expected_revision, target=target)
        else:
            text, observed, result, ledger = writer._locked_replay(
                target=target, ledger_path=ledger, operation_id=operation_id,
                fingerprint=fingerprint, expected_revision=args.expected_revision, locks=locks)
        if result is None:
            try:
                position, row = _create_candidate(text, project, target, request, operation_id)
            except _TaskAlreadyExists as exc:
                result = writer.WriterResult(operation_id=operation_id, code="revision_conflict",
                                             observed_revision=observed, detail=str(exc))
                return _creation_result(writer, args.dry_run, result, preview)
            if args.dry_run:
                return 0, {**preview, "would_execute": True, "observed_revision": observed, "preview": {
                    "row_index_0based": position, "row_after": row}}
            result, revision = writer._commit_row_and_receipt(
                target=target, text=text, row_index=position, row_line=None, candidate_row=row,
                receipt=_creation_receipt(writer, request, operation_id, fingerprint, observed, target),
                ledger_path=ledger, operation_id=operation_id, task_id=request["task"], expected_state="triaged",
                recoverable=True,
            )
            if result is None:
                result = writer.WriterResult(operation_id=operation_id, code=writer.RESULT_OK,
                                             new_revision=revision, execution="succeeded",
                                             detail=f"created {request['task']} (receipt {operation_id})")
    return _creation_result(writer, args.dry_run, result, preview)


def _creation_result(writer, dry_run, result, preview):
    from dataclasses import asdict
    from cli_diagnostics import refused

    exit_code = writer._disposition_exit_code(result.code)
    face = asdict(result)
    if dry_run:
        key = "refusal" if exit_code else "preview_result"
        if not exit_code:
            face["replayed"] = True
        return exit_code, {**preview, "would_execute": False, key: face}
    if exit_code:
        envelope = refused(result.detail or result.code, code=result.code, cause_key=result.code,
                           remedy="检查任务行、操作回执和文件修订号后重试。")
        return exit_code, {"mode": "result", "result": face, **envelope}
    return 0, {"mode": "result", "result": face}


def cmd_task_row_create(args):
    """Run the single-row creation command on the resolved project."""
    import task_row_update as writer
    from contracts import new_operation_id, require_operation_id
    from workflow_project_roots import HOST_PROJECT_ROOT

    project = Path(args.project_root or HOST_PROJECT_ROOT).resolve()
    operation_id = new_operation_id() if args.operation_id is None else args.operation_id
    try:
        require_operation_id("operation_id", operation_id)
        request = _creation_request(args)
        code, payload = _apply_creation(args, project, request, operation_id)
    except (OSError, ValueError) as exc:
        result = writer.WriterResult(
            operation_id=operation_id if re.fullmatch(r"op-[0-9a-f]{32}", operation_id) else new_operation_id(),
            code="schema_violation",
            detail=str(exc))
        code, payload = _creation_result(writer, args.dry_run, result, {
            "mode": "dry-run", "writes_performed": 0, "lock_acquired": False})
    writer._emit(payload, args.json)
    return code
