"""Read-chain prerequisite, DSH trace and governance action cost collection.

Split from ``baseline/read_chain.py`` (P2-2) for single responsibility; the
CLI and compatibility re-exports remain in ``baseline/read_chain.py``.
This module carries the G4-P2-03 prerequisite check (zstandard availability,
DSH sessions root, real governance-cost-report output), the DSH session trace
analyzer, and E8/E9 cost collection (subagent ledger, cost-report breakdown,
tool-return bytes, ZCode host rollout snapshot). Missing inputs/fields are
recorded as missing, never filled with static estimates.

Frozen baseline notes: the instrument is written for the 0.103.5 baseline tree
(DSH workspace corpus ends 2026-10-16). Reuse on another tree must review the
hard-coded note texts and source expectations.
"""

from __future__ import annotations

import gzip
import io
import json
import os

from baseline import (
    PROBE_VERSIONS,
    common_record,
    price_text,
    read_text,
    sha256_bytes,
    sha256_file,
    sha256_text,
    utc_from_timestamp,
)

SCRIPT_VERSION = PROBE_VERSIONS["read_chain"]
GOVERNANCE_COST_REPORT_SCHEMA = "governance-cost-report/1"


# ── prerequisite check (G4-P2-03) ───────────────────────────────────────────

def check_zstandard():
    try:
        import zstandard  # noqa: PLC0415 — lazy optional dependency
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "version": None, "import_error": str(exc),
                "module_path": None}
    version = getattr(zstandard, "__version__", None)
    return {"available": True, "version": version, "import_error": None,
            "module_path": getattr(zstandard, "__file__", None)}


def summarize_sessions_root(sessions_root, workspace=None):
    root = os.path.abspath(sessions_root)
    record = {
        "root": root,
        "exists": os.path.isdir(root),
        "session_file_count": 0,
        "workspace_session_count": None,
        "earliest_mtime_utc": None,
        "latest_mtime_utc": None,
        "workspace": workspace,
    }
    if not record["exists"]:
        return record
    count = 0
    workspace_count = 0
    earliest = None
    latest = None
    for dirpath, _dirnames, filenames in os.walk(root):
        if "session.v3.jsonl.zstd" not in filenames:
            continue
        path = os.path.join(dirpath, "session.v3.jsonl.zstd")
        stat = os.stat(path)
        count += 1
        if earliest is None or stat.st_mtime < earliest:
            earliest = stat.st_mtime
        if latest is None or stat.st_mtime > latest:
            latest = stat.st_mtime
        if workspace:
            ancestors = os.path.relpath(dirpath, root).split(os.sep)
            if any(workspace in part for part in ancestors):
                workspace_count += 1
    record["session_file_count"] = count
    record["workspace_session_count"] = workspace_count if workspace else count
    record["earliest_mtime_utc"] = utc_from_timestamp(earliest)
    record["latest_mtime_utc"] = utc_from_timestamp(latest)
    return record


def parse_cost_report_summary(report_path):
    """Compact summary of a governance-cost-report raw JSON (path + sha)."""
    report_path = os.path.abspath(report_path)
    with open(report_path, "rb") as handle:
        raw = handle.read()
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("schema") != GOVERNANCE_COST_REPORT_SCHEMA:
        raise ValueError("unexpected cost report schema: %r"
                         % payload.get("schema"))
    call_tokens = (payload.get("call_accounting") or {}).get("tokens") or {}
    totals_tokens = (payload.get("totals") or {}).get("tokens") or {}

    def _token_bucket(name):
        bucket = call_tokens.get(name) or {}
        return {
            "known_sum": bucket.get("known_sum"),
            "known_calls": bucket.get("known_calls"),
            "unknown_calls": bucket.get("unknown_calls"),
            "complete_total": bucket.get("complete_total"),
        }

    buckets = {
        "input_uncached": _token_bucket("input_uncached"),
        "cache_read": _token_bucket("cache_read"),
        "cache_write": _token_bucket("cache_write"),
        "output": _token_bucket("output"),
    }
    known = sum(
        (buckets[name]["known_sum"] or 0)
        for name in ("input_uncached", "cache_read", "cache_write", "output")
    )
    shares = {}
    if known:
        for name, bucket in buckets.items():
            shares[name] = round(
                (bucket["known_sum"] or 0) * 100.0 / known, 2)
    return {
        "raw_path": report_path,
        "raw_bytes": len(raw),
        "raw_sha256": sha256_bytes(raw),
        "schema": payload.get("schema"),
        "generated_at": payload.get("generated_at"),
        "sessions_root": payload.get("sessions_root"),
        "workspace_filter": payload.get("workspace_filter"),
        "scan": payload.get("scan"),
        "totals_tokens": totals_tokens,
        "call_accounting": {
            "records": (payload.get("call_accounting") or {}).get("records"),
            "calls": (payload.get("call_accounting") or {}).get("calls"),
            "tokens": buckets,
            "shares_over_known_total_pct": shares,
            "coverage": (payload.get("call_accounting") or {}).get("coverage"),
        },
        "cache_creation_note": (
            "governance-cost-report exposes cache writes as "
            "call_accounting.tokens.cache_write; legacy DSH totals.tokens "
            "carries only in/cache_read/out. In the measured corpus "
            "cache_write known_calls is 0, so cache_creation is recorded as "
            "missing (not estimated)."),
    }


def snapshot_raw_file(raw_path, out_path=None):
    """Record raw output fingerprint; optionally copy/gzip into material dir."""
    raw_path = os.path.abspath(raw_path)
    with open(raw_path, "rb") as handle:
        raw = handle.read()
    record = {
        "original_path": raw_path,
        "original_bytes": len(raw),
        "original_sha256": sha256_bytes(raw),
    }
    if out_path:
        out_path = os.path.abspath(out_path)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        if out_path.endswith(".gz"):
            with gzip.GzipFile(out_path, "wb", mtime=0) as handle:
                handle.write(raw)
        else:
            with open(out_path, "wb") as handle:
                handle.write(raw)
        record["stored_path"] = out_path
        record["stored_bytes"] = os.path.getsize(out_path)
        record["stored_sha256"] = sha256_file(out_path)
        record["compressed"] = out_path.endswith(".gz")
    return record


def build_prerequisite_report(sessions_root, workspace=None,
                              zstd_override=None, cost_report=None,
                              cost_report_invocation=None, raw_snapshot=None):
    """Assemble the G4-P2-03 prerequisite report.

    ``zstd_override`` is test injection; production calls ``check_zstandard``.
    """
    zstd = zstd_override if zstd_override is not None else check_zstandard()
    root = sessions_root or (os.environ.get("DSH_SESSIONS_ROOT") or "").strip()
    root = root or None
    sessions = summarize_sessions_root(root, workspace) if root else {
        "root": None, "exists": False, "session_file_count": 0,
        "workspace_session_count": None, "earliest_mtime_utc": None,
        "latest_mtime_utc": None, "workspace": workspace}
    cost_summary = None
    if cost_report:
        cost_summary = parse_cost_report_summary(cost_report)
    missing = []
    if not zstd.get("available"):
        missing.append("zstandard")
    if not sessions.get("exists"):
        missing.append("sessions_root")
    if cost_summary is None:
        missing.append("governance_cost_report")
    state = "available" if (zstd.get("available")
                            and sessions.get("exists")
                            and cost_summary is not None) else "missing"
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "G4-P2-03 prerequisite check",
        "state": state,
        "missing": missing,
        "zstandard": zstd,
        "sessions_root": sessions,
        "cost_report": cost_summary,
        "cost_report_invocation": cost_report_invocation,
        "raw_snapshot": raw_snapshot,
        "g4_p2_03_judgement": (
            "available" if state == "available" else
            "unavailable — record missing fields truthfully; do not "
            "substitute static estimates for end-to-end measurements"),
        "note": (
            "DSH workspace traces on this machine end 2026-10-16, before "
            "the 0.103.5 tree; zstandard + sessions root are available, but "
            "the trace-based E1 baseline on 0.103.5 still has no fresh DSH "
            "session. See read-chain-baseline.json mode disclosure."),
    })
    return result


# ── DSH trace analyzer ──────────────────────────────────────────────────────

PRE_WORK_COMMANDS = (
    "verify_workflow.py",
    "resolve_entry.py",
    "governance-bootstrap",
    "loop status",
    "loop materials",
    "check-injection-budget",
    "check-injection-contract",
    "governance-context",
)

GENERIC_READ_TOOLS = ("read", "read_file", "view_file", "readfile")
SHELL_TOOLS = ("bash", "pwsh", "powershell", "shell", "exec", "terminal",
               "command")
SEARCH_TOOLS = ("grep", "glob", "search")


def _load_trace_events(path):
    path = os.path.abspath(path)
    with open(path, "rb") as handle:
        raw = handle.read()
    if path.lower().endswith(".zstd"):
        try:
            import zstandard  # noqa: PLC0415 — lazy optional dependency
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "zstandard is unavailable for zstd trace %s: %s"
                % (path, exc))
        raw = zstandard.ZstdDecompressor().stream_reader(
            io.BytesIO(raw)).read()
    events = []
    corrupt = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line.decode("utf-8")))
        except Exception:  # noqa: BLE001
            corrupt += 1
    return events, corrupt


def _collect_text(node, out):
    if isinstance(node, dict):
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            out.append(node["text"])
            return
        for value in node.values():
            if isinstance(value, (dict, list)):
                _collect_text(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_text(item, out)


def _tool_result_text(data):
    message = data.get("message")
    if not isinstance(message, dict):
        return ""
    texts = []
    _collect_text(message.get("content"), texts)
    return "\n".join(texts)


def _result_call_id(data):
    message = data.get("message")
    if isinstance(message, dict):
        source = message.get("source")
        if isinstance(source, dict) and source.get("callId"):
            return source.get("callId")
    content = (message or {}).get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("toolCallId"):
                return part.get("toolCallId")
    return data.get("callId")


def _call_args(data):
    args = data.get("input")
    if args is None:
        args = data.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {"raw": args}
    return args if isinstance(args, dict) else {"raw": args}


def _classify_call(call, task_def):
    name = str(call.get("name") or "").lower()
    args = call.get("args") or {}
    if name in ("ask_user_question", "askuserquestion"):
        return "governance_interaction"
    if name == "skill":
        return "pre_work"
    hints = list(task_def.get("pre_work_paths") or []) + [
        ".governance", "agents.md", "claude.md",
        "commands/governance", "skills/software-project-governance",
        "docs/release", "docs/research", "docs/architecture",
    ]
    if name in GENERIC_READ_TOOLS:
        path = str(args.get("file_path") or args.get("path") or "")
        norm = path.replace("\\", "/").lower()
        return "pre_work" if any(
            hint.lower() in norm for hint in hints) else "substantive"
    if name in SHELL_TOOLS:
        cmd = str(args.get("command") or args.get("cmd") or "").lower()
        return "pre_work" if any(
            token in cmd for token in PRE_WORK_COMMANDS) else "substantive"
    if name in SEARCH_TOOLS:
        hay = str(args.get("path") or args.get("pattern") or "")
        norm = hay.replace("\\", "/").lower()
        return "pre_work" if any(
            hint.lower() in norm for hint in hints) else "substantive"
    return "substantive"


def _usage_sums(events, stop_index):
    keys = ("inputTokens", "cacheReadTokens", "outputTokens",
            "reasoningTokens", "cacheCreationTokens", "totalTokens")
    sums = {key: 0 for key in keys}
    counted = {key: 0 for key in keys}
    for index, event in enumerate(events):
        if stop_index is not None and index >= stop_index:
            break
        if event.get("type") != "assistant/message":
            continue
        data = event.get("data") or {}
        usage = data.get("usage")
        if not isinstance(usage, dict):
            continue
        for key in keys:
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                sums[key] += value
                counted[key] += 1
    return {
        "sums": {key: value for key, value in sums.items() if counted[key]},
        "coverage": {key: counted[key] for key in keys if counted[key]},
    }


def analyze_trace_events(events, task_def):
    """Analyze one DSH event stream up to the first substantive tool call."""
    calls = []
    results = {}
    for index, event in enumerate(events):
        etype = event.get("type")
        data = event.get("data") or {}
        if etype == "tool/call":
            call_id = data.get("callId") or data.get("id")
            args = _call_args(data)
            calls.append({
                "event_index": index,
                "time": event.get("time"),
                "turn": data.get("turn"),
                "step": data.get("step"),
                "call_id": call_id,
                "name": data.get("name"),
                "args": args,
            })
        elif etype == "tool/result":
            call_id = _result_call_id(data)
            text = _tool_result_text(data)
            stats = price_text(text)
            results[call_id] = {
                "event_index": index,
                "time": event.get("time"),
                "bytes": stats["bytes"],
                "chars": stats["chars"],
                "tokens_gate": stats["tokens_gate"],
                "tokens_host": stats["tokens_host"],
                "sha256": sha256_text(text),
            }
    read_steps = []
    stop = None
    stop_index = None
    for call in calls:
        kind = _classify_call(call, task_def)
        if kind == "governance_interaction":
            continue
        if kind == "substantive":
            stop = {
                "name": call["name"],
                "args_head": json.dumps(
                    call["args"], ensure_ascii=False)[:160],
                "turn": call.get("turn"),
                "step": call.get("step"),
                "event_index": call["event_index"],
                "time": call.get("time"),
            }
            stop_index = call["event_index"]
            break
        result = results.get(call["call_id"])
        step = {
            "name": call["name"],
            "args_head": json.dumps(call["args"], ensure_ascii=False)[:160],
            "call_id": call["call_id"],
            "turn": call.get("turn"),
            "result_found": result is not None,
        }
        if result:
            step.update(result)
        else:
            step.update({"bytes": 0, "chars": 0, "tokens_gate": 0,
                         "tokens_host": 0, "sha256": None})
        read_steps.append(step)
    totals = {
        "bytes": sum(s["bytes"] for s in read_steps),
        "chars": sum(s["chars"] for s in read_steps),
        "tokens_gate": sum(s["tokens_gate"] for s in read_steps),
        "tokens_host": sum(s["tokens_host"] for s in read_steps),
    }
    return {
        "task_id": task_def.get("id"),
        "event_count": len(events),
        "tool_call_count": len(calls),
        "pre_work_read_steps": read_steps,
        "totals": totals,
        "first_substantive": stop,
        "host_usage_before_stop": _usage_sums(events, stop_index),
        "classification_note": (
            "Pre-work = skill loads, governance-path reads and governance "
            "read commands; ask_user_question is skipped; any other tool "
            "call stops the startup window. Heuristic by tool name/args — "
            "disclosed because generic tools cannot be classified by name."),
    }


def analyze_dsh_trace_file(session_path, task_def):
    events, corrupt = _load_trace_events(session_path)
    record = analyze_trace_events(events, task_def)
    record.update({
        "session_path": os.path.abspath(session_path),
        "session_sha256": sha256_file(session_path),
        "corrupt_lines": corrupt,
        "script_version": SCRIPT_VERSION,
    })
    return record


# ── governance action cost collection (E8/E9) ───────────────────────────────

def parse_subagent_tally(tally_path):
    """Parse the markdown subagent usage ledger into structured rows."""
    tally_path = os.path.abspath(tally_path)
    rows = []
    unparsed = []
    text = read_text(tally_path)
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 7 or not cells[0].isdigit():
            continue
        try:
            rows.append({
                "seq": int(cells[0]),
                "subagent": cells[1],
                "workorder": cells[2],
                "item": cells[3],
                "tokens": int(cells[4].replace(",", "")),
                "tool_uses": int(cells[5].replace(",", "")),
                "duration_s": int(cells[6].replace(",", "")),
                "line_no": line_no,
                "is_review_hint": any(
                    token in (cells[1] + cells[3]) for token in
                    ("审查", "复核", "复审", "review")),
            })
        except ValueError:
            unparsed.append({"line_no": line_no, "cells": cells[:7]})
    tokens = [r["tokens"] for r in rows]
    tokens_sorted = sorted(tokens)
    return {
        "source_path": tally_path,
        "source_bytes": os.path.getsize(tally_path),
        "source_sha256": sha256_file(tally_path),
        "schema": "subagent-cost-ledger/1",
        "rows": rows,
        "row_count": len(rows),
        "unparsed": unparsed,
        "tokens_total": sum(tokens),
        "tokens_median": (tokens_sorted[len(tokens_sorted) // 2]
                          if tokens_sorted else None),
        "tool_uses_total": sum(r["tool_uses"] for r in rows),
        "duration_s_total": sum(r["duration_s"] for r in rows),
        "fields_recorded": [
            "seq", "subagent", "workorder", "item", "tokens",
            "tool_uses", "duration_s"],
        "fields_not_returned_by_host": [
            "injection_surface_manifest", "review_round_kind_structured",
            "role_enum", "workorder_type_enum"],
        "note": (
            "Host returns only token total, tool_use count and duration per "
            "subagent (caliber in subagent-cost-tally.md); role / injection "
            "surface / re-review are not structured host fields and are only "
            "hinted from the free-text item column."),
    }


def scan_tool_return_bytes(sessions_root, workspace=None):
    """Sum text bytes of tool/result events over DSH workspace traces."""
    root = os.path.abspath(sessions_root)
    if not os.path.isdir(root):
        return {"available": False, "reason": "sessions_root_missing",
                "root": root}
    try:
        import zstandard  # noqa: PLC0415 — lazy optional dependency
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": "zstandard_missing",
                "scan_error": str(exc), "root": root}
    import time

    started = time.perf_counter()
    total_bytes = 0
    result_count = 0
    sessions_seen = 0
    sessions_scanned = 0
    files_failed = 0
    earliest = None
    latest = None
    per_session = []
    for dirpath, _dirnames, filenames in os.walk(root):
        if "session.v3.jsonl.zstd" not in filenames:
            continue
        path = os.path.join(dirpath, "session.v3.jsonl.zstd")
        stat = os.stat(path)
        sessions_seen += 1
        if workspace:
            ancestors = os.path.relpath(dirpath, root).split(os.sep)
            if not any(workspace in part for part in ancestors):
                continue
        if earliest is None or stat.st_mtime < earliest:
            earliest = stat.st_mtime
        if latest is None or stat.st_mtime > latest:
            latest = stat.st_mtime
        sessions_scanned += 1
        try:
            with open(path, "rb") as handle:
                raw = zstandard.ZstdDecompressor().stream_reader(
                    io.BytesIO(handle.read())).read()
        except Exception:  # noqa: BLE001
            files_failed += 1
            continue
        session_bytes = 0
        session_results = 0
        for line in raw.splitlines():
            if b'"tool/result"' not in line:
                continue
            try:
                event = json.loads(line.decode("utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if event.get("type") != "tool/result":
                continue
            text = _tool_result_text(event.get("data") or {})
            size = len(text.encode("utf-8"))
            session_bytes += size
            session_results += 1
        total_bytes += session_bytes
        result_count += session_results
        per_session.append({
            "file": os.path.relpath(path, root).replace("\\", "/"),
            "results": session_results,
            "text_bytes": session_bytes,
            "mtime_utc": utc_from_timestamp(stat.st_mtime),
        })
    per_session_sorted = sorted(per_session,
                                key=lambda item: item["text_bytes"],
                                reverse=True)
    return {
        "available": True,
        "source": "DSH session.v3.jsonl.zstd tool/result message content "
                  "(text fields only; UTF-8 bytes)",
        "sessions_root": root,
        "workspace_filter": workspace,
        "sessions_seen": sessions_seen,
        "sessions_scanned": sessions_scanned,
        "files_failed": files_failed,
        "tool_result_events": result_count,
        "text_bytes_total": total_bytes,
        "mean_bytes_per_scanned_session": (
            round(total_bytes / sessions_scanned, 1)
            if sessions_scanned else None),
        "period_utc": {
            "earliest_file_mtime": utc_from_timestamp(earliest),
            "latest_file_mtime": utc_from_timestamp(latest)},
        "top_sessions": per_session_sorted[:5],
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "note": (
            "governance-cost-report does not expose tool return bytes; the "
            "raw DSH trace tool/result content is the source. This corpus "
            "covers this workspace's DSH sessions up to 2026-10-16, not "
            "the 0.103.5 tree."),
    }


def summarize_zcode_rollout(rollout_dir=None):
    """Summarize ZCode host model-io rollout usage (supplementary host)."""
    rollout_dir = rollout_dir or os.path.join(
        os.path.expanduser("~"), ".zcode", "cli", "rollout")
    result = {
        "rollout_dir": os.path.abspath(rollout_dir),
        "exists": os.path.isdir(rollout_dir),
        "files": [],
        "totals": None,
        "note": (
            "ZCode host actual usage snapshot (model-io request records). "
            "Fields are inputTokens/cacheReadTokens/outputTokens/"
            "reasoningTokens; cacheCreationTokens is absent in this host. "
            "Includes harness context, not only governance reads."),
    }
    if not result["exists"]:
        return result
    totals = {"requests": 0, "inputTokens": 0, "cacheReadTokens": 0,
              "outputTokens": 0, "reasoningTokens": 0}
    files = []
    for name in sorted(os.listdir(rollout_dir)):
        if not (name.startswith("model-io-") and name.endswith(".jsonl")):
            continue
        path = os.path.join(rollout_dir, name)
        session_input = session_cache = session_out = session_reason = 0
        requests = 0
        first_at = None
        last_at = None
        first_usage = None
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                requests += 1
                usage = (payload.get("response") or {}).get("usage") or {}
                if first_usage is None:
                    first_usage = dict(usage)
                session_input += usage.get("inputTokens", 0) or 0
                session_cache += usage.get("cacheReadTokens", 0) or 0
                session_out += usage.get("outputTokens", 0) or 0
                session_reason += usage.get("reasoningTokens", 0) or 0
                started = payload.get("startedAt")
                if started:
                    if first_at is None or started < first_at:
                        first_at = started
                    if last_at is None or started > last_at:
                        last_at = started
        stat = os.stat(path)
        files.append({
            "file": os.path.abspath(path),
            "bytes": stat.st_size,
            "sha256": sha256_file(path),
            "requests": requests,
            "first_started_at": first_at,
            "last_started_at": last_at,
            "inputTokens": session_input,
            "cacheReadTokens": session_cache,
            "outputTokens": session_out,
            "reasoningTokens": session_reason,
            "first_request_usage": first_usage,
            "kind": "subagent" if "subagent" in name else "main",
        })
        totals["requests"] += requests
        totals["inputTokens"] += session_input
        totals["cacheReadTokens"] += session_cache
        totals["outputTokens"] += session_out
        totals["reasoningTokens"] += session_reason
    result["files"] = files
    result["totals"] = totals
    return result


def build_cost_collection(project_root, sessions_root=None, workspace=None,
                          cost_report=None, cost_report_raw_snapshot=None,
                          tally_path=None, include_tool_returns=True,
                          rollout_dir=None):
    project_root = os.path.abspath(project_root)
    tally_path = tally_path or os.path.join(
        project_root, ".governance", "materials", "DOC-030",
        "subagent-cost-tally.md")
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "governance action cost collection (E8/E9)",
        "project_root": project_root,
        "subagent_usage_ledger": (
            parse_subagent_tally(tally_path)
            if os.path.isfile(tally_path) else
            {"available": False, "reason": "tally_missing",
             "source_path": tally_path}),
        "governance_cost_report": (
            parse_cost_report_summary(cost_report) if cost_report else
            {"available": False, "reason": "cost_report_path_not_supplied"}),
        "cost_report_raw_snapshot": cost_report_raw_snapshot,
        "host_usage_zcode_rollout": summarize_zcode_rollout(rollout_dir),
    })
    if include_tool_returns:
        if sessions_root:
            result["tool_return_bytes"] = scan_tool_return_bytes(
                sessions_root, workspace)
        else:
            result["tool_return_bytes"] = {
                "available": False, "reason": "sessions_root_not_supplied"}
    else:
        result["tool_return_bytes"] = {
            "available": False, "reason": "scan_skipped_by_caller"}
    missing = []
    cost = result.get("governance_cost_report") or {}
    if not cost.get("raw_path"):
        missing.append("governance_cost_report.input/cache_read/cache_creation")
    else:
        tokens = ((cost.get("call_accounting") or {}).get("tokens") or {})
        if not (tokens.get("cache_write") or {}).get("known_calls"):
            missing.append("cache_creation (DSH cache_write known_calls=0)")
    if not (result.get("tool_return_bytes") or {}).get("available"):
        missing.append("tool_return_bytes")
    host = result.get("host_usage_zcode_rollout") or {}
    if not host.get("files"):
        missing.append("zcode_host_usage")
    if any("cacheCreationTokens" not in
           ((f.get("first_request_usage") or {})) for f in host.get("files", [])):
        missing.append("cache_creation (ZCode host has no cacheCreationTokens)")
    result["missing_fields"] = missing
    result["caliber"] = {
        "tokens": "governance-cost-report uses cumulative request volumes; "
                  "input/cache_read/out are raw-summed legacy totals; "
                  "call_accounting.cache_write maps cache_creation and its "
                  "known coverage is disclosed",
        "tool_return_bytes": "sum of UTF-8 bytes of text fields in DSH "
                             "tool/result messages (raw trace content)",
        "subagent_ledger": "host-reported tokens/tool_uses/duration_s; "
                           "coordination session self-usage is separate",
    }
    return result
