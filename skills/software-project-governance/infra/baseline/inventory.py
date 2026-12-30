"""Side-ledger inventory + cutover volume + G1 reference scan + E10 scan.

D0 deliverables covered (architecture §9.2 items 6, and baseline inputs for
G1/E6/E10):

* every machine-generated top-level file under ``.governance/``: physical
  lines, bytes, category, record count and growth where the file carries
  per-record timestamps (JSON snapshots without history are recorded as
  growth unavailable, never guessed);
* E6 evidence-ledger 7-day / 30-day added bytes per day recomputed on the
  0.103.5 tree, with the current margin to the 400 KB / 650 KB lines;
* one cutover snapshot/watermark volume reading: hot ``evidence-log.md`` +
  ``archive/evidence/*.md`` EVD rows (count, row-text bytes, watermark
  JSON bytes, snapshot source bytes + manifest bytes);
* G1 existing-reference scan: share of citation-bearing rows that carry a
  line-text SHA-256 fingerprint in the §4.2 grammar;
* E10 default read-surface scan: whether any existing default read entry
  returns a whole hot ledger file into its output.

Usage:
    python .../baseline/inventory.py --project-root <repo> --out <json>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    count_lines_bytes,
    decode_output,
    ensure_console_utf8,
    file_fingerprint,
    parse_utc,
    read_json,
    read_text,
    run_capture,
    sha256_bytes,
    sha256_text,
    utc_now,
    write_json,
)
from baseline import search_bench  # noqa: E402

SCRIPT_VERSION = PROBE_VERSIONS["inventory"]
INVENTORY_SCHEMA = "governance-ledger-inventory/1"

DAY = 86400.0
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RECORD_ID_RE = re.compile(
    r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?\b")
LINE_TEXT_FP_RE = re.compile(r"行文本[^|]{0,40}[0-9a-f]{64}")

EVIDENCE_WARN_BYTES = 400000
EVIDENCE_ERROR_BYTES = 650000

LOG_JSONL = {
    "loop-event-log.jsonl",
    "plan-tracker.md.ops.jsonl",
    "enforcement-log.jsonl",
    "pending-audits19-receipt.jsonl",
    "premise-events.jsonl",
    ".write-guard-deferred-ledger.jsonl",
}


def classify_file(name):
    if name in ("plan-tracker.md", "evidence-log.md", "decision-log.md",
                "risk-log.md"):
        return "ledger"
    if name.startswith(".write-guard-"):
        return "write-guard"
    if name == "governance-store-ops.json":
        return "store-ops"
    if name in LOG_JSONL:
        return "event-or-ops-log"
    if name in ("flow-unit-runtime.json", "execution-packets.json",
                "pending-questions.json", "tpa-last-run.json",
                "tpa-last-run.txt", "flow-unit-approval-manifest.json",
                "execution-isolation.json", "delivery-contract.json",
                "delivery-receipt.json", "agent-locks.json",
                "baselines.json", "exceptions.json",
                "paused-wip-hashes.json", "loop-exit-candidates.json"):
        return "runtime-state"
    if name.endswith(".lock"):
        return "lock-file"
    if name.startswith(".tmp-"):
        return "temp"
    if name.startswith("review-") or name.startswith("REL-"):
        return "review-receipt"
    if name in ("project-principles.md",):
        return "principle-doc"
    return "other"


def _infer_json_counts(name, payload):
    if not isinstance(payload, dict):
        if isinstance(payload, list):
            return {"record_count": len(payload)}
        return {}
    if name == "governance-store-ops.json":
        operations = payload.get("operations") or {}
        commands = Counter(
            entry.get("command") for entry in operations.values()
            if isinstance(entry, dict))
        lock_commands = sum(
            count for command, count in commands.items()
            if str(command).startswith("locks-"))
        total = len(operations)
        return {
            "record_count": total,
            "command_counts": dict(commands),
            "lock_command_count": lock_commands,
            "lock_command_share_pct": (
                round(lock_commands * 100.0 / total, 2) if total else None),
        }
    if name == "flow-unit-runtime.json":
        units = payload.get("flow_units") or []
        return {
            "record_count": len(units),
            "runtime_status_counts": dict(Counter(
                unit.get("runtime_status") for unit in units)),
            "gate_status_counts": dict(Counter(
                (unit.get("gate_state") or {}).get("status")
                for unit in units)),
            "active_loop_count": sum(
                1 for unit in units
                if (unit.get("loop_state") or {}).get("active_loop")),
        }
    if name == "execution-packets.json":
        packets = payload.get("packets") or {}
        return {
            "record_count": len(packets) if isinstance(packets, dict)
            else len(packets),
            "generated_at": payload.get("generated_at"),
        }
    if name == "pending-questions.json":
        items = payload.get("items") or []
        return {
            "record_count": len(items),
            "blocking_items": sum(1 for item in items
                                  if item.get("blocking")),
            "awaiting_result_items": sum(
                1 for item in items if item.get("awaiting_result")),
        }
    if name == "agent-locks.json":
        return {
            "record_count": len(payload.get("active_tasks") or {}) + len(
                payload.get("file_locks") or {}),
            "active_tasks": len(payload.get("active_tasks") or {}),
            "file_locks": len(payload.get("file_locks") or {}),
        }
    if name == ".write-guard-state.json":
        files = payload.get("files") or {}
        return {"record_count": len(files),
                "updated_at": payload.get("updated_at")}
    if name == ".write-guard-violations.json":
        violations = payload.get("violations") or []
        return {"record_count": len(violations) if isinstance(
            violations, list) else len(violations or {}),
            "updated_at": payload.get("updated_at")}
    if name == "tpa-last-run.json":
        return {"date": payload.get("date"),
                "report_schema_version": payload.get("report_schema_version")}
    if name == "flow-unit-approval-manifest.json":
        return {"keys": len(payload)}
    if name == "delivery-contract.json":
        return {"keys": len(payload)}
    return {"keys": len(payload)}


def _parse_timestamp_value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = float(value)
        if value > 1e12:
            value = value / 1e9
        if 1e9 < value < 4e9:
            return value
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if DATE_RE.match(text):
        return parse_utc(text + "T00:00:00Z")
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", text):
        try:
            return parse_utc(text)
        except ValueError:
            return None
    return None


TIMESTAMP_KEYS = ("timestamp", "ts", "recorded_at", "updated_at", "date",
                  "observed_at", "created_at", "last_asked_at",
                  "registered_at")


def _row_timestamp(record):
    if not isinstance(record, dict):
        return None
    for key in TIMESTAMP_KEYS:
        if key in record:
            parsed = _parse_timestamp_value(record[key])
            if parsed is not None:
                return parsed
    return None


def growth_windows(now_ts=None):
    now_ts = now_ts if now_ts is not None else parse_utc(utc_now())
    return {
        7: (now_ts - 7 * DAY, now_ts),
        30: (now_ts - 30 * DAY, now_ts),
    }


def _ledger_growth(path, name, date_index, now_ts):
    windows = growth_windows(now_ts)
    counts = {}
    bytes_by_window = {}
    future = 0
    rows_without_date = 0
    total_rows = 0
    for line in read_text(path).splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) <= date_index:
            rows_without_date += 1
            continue
        cell = cells[date_index]
        if not DATE_RE.match(cell):
            rows_without_date += 1
            continue
        try:
            date_ts = parse_utc(cell + "T00:00:00Z")
        except ValueError:
            rows_without_date += 1
            continue
        total_rows += 1
        if date_ts > now_ts + DAY:
            future += 1
            continue
        row_bytes = len(stripped.encode("utf-8"))
        for days, (start, end) in windows.items():
            if start <= date_ts <= end:
                counts[days] = counts.get(days, 0) + 1
                bytes_by_window[days] = bytes_by_window.get(
                    days, 0) + row_bytes
    return {
        "status": "measured_from_row_dates",
        "basis": "row date cell; row bytes = UTF-8 bytes of the row line "
                 "text; bytes_per_day = window bytes / window days",
        "windows": {
            "d7": {
                "rows": counts.get(7, 0),
                "bytes": bytes_by_window.get(7, 0),
                "bytes_per_day": round(bytes_by_window.get(7, 0) / 7.0, 1),
            },
            "d30": {
                "rows": counts.get(30, 0),
                "bytes": bytes_by_window.get(30, 0),
                "bytes_per_day": round(bytes_by_window.get(30, 0) / 30.0,
                                       1),
            },
        },
        "dated_rows_total": total_rows,
        "future_dated_rows_excluded": future,
        "rows_without_date": rows_without_date,
    }


def _jsonl_growth(path, now_ts):
    windows = growth_windows(now_ts)
    counts = {7: 0, 30: 0}
    bytes_window = {7: 0, 30: 0}
    lines_total = 0
    lines_without_timestamp = 0
    lines_unparseable = 0
    for line in read_text(path).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lines_total += 1
        try:
            record = json.loads(stripped)
        except ValueError:
            lines_unparseable += 1
            continue
        stamp = _row_timestamp(record)
        if stamp is None:
            lines_without_timestamp += 1
            continue
        size = len(stripped.encode("utf-8"))
        for days, (start, end) in windows.items():
            if start <= stamp <= end:
                counts[days] += 1
                bytes_window[days] += size
    return {
        "status": "measured_from_line_timestamps",
        "basis": "line timestamp field; line bytes = UTF-8 bytes of the "
                 "JSON line text; bytes_per_day = window bytes / window days",
        "windows": {
            "d7": {
                "rows": counts[7], "bytes": bytes_window[7],
                "bytes_per_day": round(bytes_window[7] / 7.0, 1)},
            "d30": {
                "rows": counts[30], "bytes": bytes_window[30],
                "bytes_per_day": round(bytes_window[30] / 30.0, 1)},
        },
        "lines_total": lines_total,
        "lines_without_timestamp": lines_without_timestamp,
        "lines_unparseable": lines_unparseable,
    }


def _json_ops_growth(path, now_ts):
    payload = read_json(path)
    operations = payload.get("operations") or {}
    if not isinstance(operations, dict):
        return {"status": "not_available",
                "reason": "operations is not a dict"}
    windows = growth_windows(now_ts)
    counts = {7: 0, 30: 0}
    estimated_bytes = {7: 0, 30: 0}
    total = len(operations)
    total_file_bytes = os.path.getsize(path)
    mean_entry_bytes = total_file_bytes / total if total else 0
    without_stamp = 0
    for entry in operations.values():
        stamp = _row_timestamp(entry)
        if stamp is None:
            without_stamp += 1
            continue
        for days, (start, end) in windows.items():
            if start <= stamp <= end:
                counts[days] += 1
    for days in (7, 30):
        estimated_bytes[days] = int(counts[days] * mean_entry_bytes)
    return {
        "status": "measured_from_operation_timestamps",
        "basis": "per-operation recorded_at/updated_at; record growth is "
                 "exact; bytes_per_day uses file_bytes/records mean entry "
                 "size (estimated, labelled)",
        "windows": {
            "d7": {
                "rows": counts[7], "bytes_estimated": estimated_bytes[7],
                "bytes_per_day_estimated": round(
                    estimated_bytes[7] / 7.0, 1)},
            "d30": {
                "rows": counts[30], "bytes_estimated": estimated_bytes[30],
                "bytes_per_day_estimated": round(
                    estimated_bytes[30] / 30.0, 1)},
        },
        "records_total": total,
        "records_without_timestamp": without_stamp,
        "mean_entry_bytes": round(mean_entry_bytes, 1),
    }


def inspect_top_level_file(gov_dir, name, now_ts):
    path = os.path.join(gov_dir, name)
    fp = file_fingerprint(path)
    record = {
        "name": name,
        "category": classify_file(name),
        "bytes": fp["bytes"],
        "lines": fp["lines"],
        "mtime_utc": fp["mtime_utc"],
        "sha256": fp["sha256"],
    }
    if name.endswith(".json"):
        try:
            payload = read_json(path)
            record["structure"] = _infer_json_counts(name, payload)
            if name == "governance-store-ops.json":
                count = record["structure"].get("record_count") or 0
                record["structure"]["mean_entry_bytes"] = (
                    round(fp["bytes"] / count, 1) if count else None)
        except (OSError, ValueError):
            record["structure"] = {"parse_error": True}
    if name == ".write-guard-deferred-ledger.jsonl":
        kinds = Counter()
        zero_hit = 0
        for line in read_text(path).splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            kind = entry.get("kind")
            kinds[kind] += 1
            if (kind == "observation_face" and entry.get("hits") == 0
                    and entry.get("fired") == 0):
                zero_hit += 1
        record["structure"] = {
            "record_count": sum(kinds.values()),
            "kind_counts": dict(kinds),
            "zero_hit_observation_rows": zero_hit,
            "deferred_hit_rows": kinds.get("deferred_hit", 0),
        }
    if name in ("evidence-log.md", "decision-log.md", "risk-log.md"):
        date_index = 1 if name in ("decision-log.md", "risk-log.md") else 7
        record["growth"] = _ledger_growth(path, name, date_index, now_ts)
    elif name == "plan-tracker.md":
        record["growth"] = {
            "status": "not_available",
            "reason": "plan-tracker rows have no per-row date cell; growth "
                      "is observable through plan-tracker.md.ops.jsonl"}
    elif name == "governance-store-ops.json":
        record["growth"] = _json_ops_growth(path, now_ts)
    elif name in LOG_JSONL:
        record["growth"] = _jsonl_growth(path, now_ts)
    elif name in ("pending-questions.json",):
        payload = read_json(path)
        items = payload.get("items") or []
        counts = {7: 0, 30: 0}
        windows = growth_windows(now_ts)
        for item in items:
            stamp = _row_timestamp(item)
            if stamp is None:
                continue
            for days, (start, end) in windows.items():
                if start <= stamp <= end:
                    counts[days] += 1
        record["growth"] = {
            "status": "activity_count_only",
            "reason": "single JSON snapshot; byte growth has no append "
                      "history; item activity timestamps counted instead",
            "windows": {
                "d7": {"items_active": counts[7]},
                "d30": {"items_active": counts[30]},
            },
        }
    elif name.endswith(".lock"):
        record["growth"] = {"status": "not_applicable",
                            "reason": "lock/non-content file"}
    else:
        record["growth"] = {
            "status": "not_available",
            "reason": "single-file snapshot without per-record append "
                      "history; no historical samples captured by D0",
        }
    return record


def inventory_top_level(gov_dir, now_ts=None):
    now_ts = now_ts if now_ts is not None else parse_utc(utc_now())
    files = []
    names = []
    for entry in os.scandir(gov_dir):
        if entry.is_file(follow_symlinks=False):
            names.append(entry.name)
    for name in sorted(names):
        files.append(inspect_top_level_file(gov_dir, name, now_ts))
    evidence = next((item for item in files
                     if item["name"] == "evidence-log.md"), None)
    e6 = None
    if evidence:
        growth = evidence["growth"]["windows"]
        e6 = {
            "evidence_log_bytes": evidence["bytes"],
            "d7_bytes_per_day": growth["d7"]["bytes_per_day"],
            "d30_bytes_per_day": growth["d30"]["bytes_per_day"],
            "d7_rows": growth["d7"]["rows"],
            "d30_rows": growth["d30"]["rows"],
            "margin_to_warn_400000": EVIDENCE_WARN_BYTES - evidence["bytes"],
            "margin_to_error_650000": EVIDENCE_ERROR_BYTES - evidence["bytes"],
        }
        for label, key in (("d7", "d7_bytes_per_day"),
                           ("d30", "d30_bytes_per_day")):
            if growth[label]["bytes_per_day"] > 0:
                e6["days_to_error_line_by_%s" % label] = round(
                    max(0, EVIDENCE_ERROR_BYTES - evidence["bytes"])
                    / growth[label]["bytes_per_day"], 2)
    return {
        "schema": INVENTORY_SCHEMA,
        "script_version": SCRIPT_VERSION,
        "governance_dir": os.path.abspath(gov_dir),
        "file_count": len(files),
        "total_bytes": sum(item["bytes"] for item in files),
        "total_lines": sum(item["lines"] for item in files),
        "files": files,
        "e6_evidence_growth": e6,
    }


def cutover_volume(gov_dir):
    """Measure hot evidence + archive/evidence EVD rows and snapshot size."""
    hot_path = os.path.join(gov_dir, "evidence-log.md")
    archive_dir = os.path.join(gov_dir, "archive", "evidence")
    paths = []
    if os.path.isfile(hot_path):
        paths.append(("hot", hot_path))
    if os.path.isdir(archive_dir):
        for name in sorted(os.listdir(archive_dir)):
            if name.endswith(".md"):
                paths.append(("archive", os.path.join(archive_dir, name)))
    source_files = []
    evd_rows = []
    for scope, path in paths:
        text = read_text(path)
        rel = os.path.relpath(path, gov_dir).replace("\\", "/")
        file_rows = []
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if not cells:
                continue
            row_id = cells[0].lstrip(">").strip()
            if re.match(r"^EVD-\d+$", row_id):
                row_bytes = len(line.encode("utf-8"))
                file_rows.append({
                    "id": row_id, "line_no": line_no,
                    "row_sha256": sha256_text(line),
                    "bytes": row_bytes,
                })
        evd_rows.extend([dict(row, scope=scope, src=rel) for row in file_rows])
        with open(path, "rb") as handle:
            raw = handle.read()
        source_files.append({
            "scope": scope, "path": rel,
            "bytes": os.path.getsize(path),
            "lines": count_lines_bytes(raw),
            "evd_rows": len(file_rows),
            "evd_row_bytes": sum(row["bytes"] for row in file_rows),
        })
    watermark_entries = [
        {"id": row["id"], "row_sha256": row["row_sha256"]}
        for row in evd_rows
    ]
    watermark_bytes = len(json.dumps(
        watermark_entries, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"))
    manifest = []
    for item in source_files:
        with open(os.path.join(gov_dir, item["path"]), "rb") as handle:
            raw = handle.read()
        manifest.append({
            "path": item["path"], "bytes": item["bytes"],
            "sha256": sha256_bytes(raw),
        })
    manifest_bytes = len(json.dumps(
        manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return {
        "schema": "cutover-volume/1",
        "scope": "hot evidence-log.md + archive/evidence/*.md (all EVD rows, "
                 "machine-marked or not)",
        "source_files": source_files,
        "snapshot_source_bytes": sum(item["bytes"] for item in source_files),
        "snapshot_manifest_bytes_compact": manifest_bytes,
        "snapshot_total_bytes_estimate": (
            sum(item["bytes"] for item in source_files) + manifest_bytes),
        "watermark": {
            "evd_row_count": len(evd_rows),
            "evd_row_text_bytes": sum(row["bytes"] for row in evd_rows),
            "json_bytes_compact": watermark_bytes,
            "scope_split": dict(Counter(row["scope"] for row in evd_rows)),
            "hot_rows": sum(1 for row in evd_rows if row["scope"] == "hot"),
            "archive_rows": sum(
                1 for row in evd_rows if row["scope"] == "archive"),
        },
        "notes": (
            "Cutover snapshot/watermark do not exist yet (D9 is 0.106.0). "
            "This is the size of the intended set: all EVD rows in hot "
            "evidence-log.md plus archive/evidence/*.md, regardless of "
            "machine marker; watermark JSON bytes are compact pair objects; "
            "snapshot total adds a compact manifest approximation."),
    }


def reference_fingerprint_scan(gov_dir):
    """G1 baseline: citation-bearing rows vs line-text fingerprint share."""
    rows, _sources = search_bench.parse_rows(gov_dir)
    ledger_citation_rows = 0
    ledger_fp_rows = 0
    by_category = {}
    for row in rows:
        text = row["text"]
        own_id = row["id"]
        ids = set(RECORD_ID_RE.findall(text))
        if own_id:
            ids.discard(own_id)
        if not ids:
            continue
        ledger_citation_rows += 1
        family = row["family"]
        counter = by_category.setdefault(family, {
            "citation_rows": 0, "line_text_fingerprint_rows": 0})
        counter["citation_rows"] += 1
        if LINE_TEXT_FP_RE.search(text):
            ledger_fp_rows += 1
            counter["line_text_fingerprint_rows"] += 1
    review_files = []
    for name in sorted(os.listdir(gov_dir)):
        if name.startswith("review-") and name.endswith(".md"):
            review_files.append(os.path.join(gov_dir, name))
    review_with_ids = 0
    review_with_fp = 0
    for path in review_files:
        text = read_text(path)
        if RECORD_ID_RE.search(text):
            review_with_ids += 1
        if LINE_TEXT_FP_RE.search(text):
            review_with_fp += 1
    return {
        "scope": "hot+archive ledger rows (search_bench parser) for "
                 "decision/review/closeout style citations + top-level "
                 "review-*.md files",
        "ledger_citation_rows": ledger_citation_rows,
        "ledger_rows_with_line_text_fingerprint": ledger_fp_rows,
        "ledger_fingerprint_share_pct": (
            round(ledger_fp_rows * 100.0 / ledger_citation_rows, 3)
            if ledger_citation_rows else None),
        "by_family": by_category,
        "review_files": len(review_files),
        "review_files_with_record_ids": review_with_ids,
        "review_files_with_line_text_fingerprint": review_with_fp,
        "definition": (
            "Citation-bearing row = table/heading row with at least one "
            "record ID token other than its own row id; fingerprint-bearing "
            "= row contains '行文本' followed within 40 chars by a 64-hex "
            "sha256 (the §4.2 line-text grammar). Existing file/report "
            "sha256 values are not counted as line-text fingerprints."),
        "reading_note": (
            "D0 first-stage baseline of existing references; D2 rule scores "
            "only rows added after the rule takes effect, so this number is "
            "record-only and does not assert the >=99% target."),
    }


def e10_read_surface_scan(project_root, unit="FEAT-143", timeout=120):
    """Check whether default read surfaces return a whole hot ledger.

    ``unit`` defaults to the frozen 0.103.5/D0 baseline slice unit FEAT-143;
    pass another unit when reusing this probe on a different tree.
    """
    project_root = os.path.abspath(project_root)
    verify = os.path.join(
        project_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py")
    gov_dir = os.path.join(project_root, ".governance")
    hot_texts = {}
    for name in ("plan-tracker.md", "evidence-log.md", "decision-log.md",
                 "risk-log.md"):
        path = os.path.join(gov_dir, name)
        if os.path.isfile(path):
            hot_texts[name] = (read_text(path), os.path.getsize(path))
    surfaces = [
        ("governance-bootstrap", ["governance-bootstrap", "--format", "json"]),
        ("governance-bootstrap-text",
         ["governance-bootstrap", "--format", "text"]),
        ("loop-status-default", ["loop", "status", "--json"]),
        ("loop-status-unit", ["loop", "status", "--unit", unit, "--json"]),
        ("loop-materials",
         ["loop", "materials", "--unit", unit, "--query", "D0", "--json"]),
    ]
    results = []
    for label, argv in surfaces:
        outcome = run_capture(
            [sys.executable, verify] + argv, cwd=project_root,
            timeout=timeout)
        output_text = decode_output(outcome["stdout"])
        contained = []
        for name, (text, size) in hot_texts.items():
            if text and len(output_text) >= len(text) and text in output_text:
                contained.append(name)
        results.append({
            "surface": label,
            "argv": argv,
            "exit_code": outcome["exit_code"],
            "output_bytes": outcome["stdout_bytes"],
            "duration_ms": outcome["duration_ms"],
            "contains_full_hot_ledger": contained,
            "reads_full_ledger": bool(contained),
        })
    undelivered = [
        {"surface": "governance-progress", "status": "not_delivered (D4, "
         "0.104.0)"},
        {"surface": "search-entry", "status": "not_delivered (D2, 0.104.0); "
         "loop materials is metadata-only, not the index search entry"},
    ]
    return {
        "scope": "default read surfaces available on the 0.103.5 tree: "
                 "governance-bootstrap (json/text), loop status (default / "
                 "single unit), loop materials; progress and search entry "
                 "are not delivered yet",
        "surfaces": results,
        "undelivered_surfaces": undelivered,
        "count_reading_full_hot_ledger": sum(
            1 for item in results if item["reads_full_ledger"]),
        "count_units_in_scope": len(results),
        "definition": (
            "An entry reads a hot ledger whole-file when the full decoded "
            "file text appears as a substring of its output (return body / "
            "context), not merely internal parsing."),
    }


def build_inventory(project_root, now_ts=None, unit="FEAT-143"):
    project_root = os.path.abspath(project_root)
    gov_dir = os.path.join(project_root, ".governance")
    top = inventory_top_level(gov_dir, now_ts)
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "governance side-ledger inventory",
        "project_root": project_root,
        "top_level": top,
        "cutover_volume": cutover_volume(gov_dir),
        "g1_reference_scan": reference_fingerprint_scan(gov_dir),
        "e10_surface_scan": e10_read_surface_scan(project_root, unit=unit),
    })
    return result


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 governance side-ledger inventory")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--unit", default="FEAT-143",
                        help="baseline task unit for E10 reads (default "
                             "FEAT-143 for the 0.103.5 frozen baseline)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    result = build_inventory(args.project_root, unit=args.unit)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "top_level_files": result["top_level"]["file_count"],
        "top_level_bytes": result["top_level"]["total_bytes"],
        "e6": result["top_level"]["e6_evidence_growth"],
        "cutover": result["cutover_volume"]["watermark"],
        "g1_ledger_fp_share": result["g1_reference_scan"][
            "ledger_fingerprint_share_pct"],
        "e10_full_ledger_surfaces": result["e10_surface_scan"][
            "count_reading_full_hot_ledger"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
