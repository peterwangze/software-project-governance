"""Installed-version inventory probe (D0 item 8; §9.2 / §10.4 / §6.3).

Read-only sweep of local host plugin-cache roots for installed
``software-project-governance`` version directories (version list + the
directory's last-modified time), plus an old-version write reconciliation
count from ``ledger-events.jsonl`` ``ingest`` events grouped by the writer
version carried in the ingest payload (if the event log / writer-version
field is absent, the reading is recorded as missing, not estimated).

Scope disclosure: local machine plugin caches only; WSL and other
environments are not covered (§12 item 23).

Usage:
    python .../baseline/installed_versions.py --project-root <repo> \
        --out <installed-versions.json> [--home <dir>] [--since <iso>]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    ensure_console_utf8,
    parse_utc,
    read_json,
    read_text,
    sha256_file,
    utc_from_timestamp,
    write_json,
)

SCRIPT_VERSION = PROBE_VERSIONS["installed_versions"]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z._-]+)?$")
PLUGIN_DIR_NAME = "software-project-governance"


def candidate_cache_roots(home=None):
    home = os.path.abspath(home or os.path.expanduser("~"))
    return [
        ("zcode", os.path.join(home, ".zcode", "cli", "plugins", "cache")),
        ("claude", os.path.join(home, ".claude", "plugins", "cache")),
        ("codex", os.path.join(home, ".codex", "plugins", "cache")),
        ("dsh", os.path.join(home, ".dsh", "plugins", "cache")),
        ("gemini", os.path.join(home, ".gemini", "extensions")),
        ("opencode", os.path.join(home, ".config", "opencode", "plugins",
                                  "cache")),
        ("pi", os.path.join(home, ".pi", "agent", "plugins", "cache")),
    ]


def _dir_info(path):
    stat = os.stat(path)
    latest = None
    for entry in os.scandir(path):
        try:
            child_stat = entry.stat()
        except OSError:
            continue
        if latest is None or child_stat.st_mtime > latest:
            latest = child_stat.st_mtime
    return {
        "path": os.path.abspath(path),
        "dir_mtime_utc": utc_from_timestamp(stat.st_mtime),
        "dir_mtime_ns": stat.st_mtime_ns,
        "latest_entry_mtime_utc": utc_from_timestamp(latest)
        if latest is not None else None,
    }


def scan_host_caches(home=None, extra_roots=None):
    home = os.path.abspath(home or os.path.expanduser("~"))
    roots = candidate_cache_roots(home)
    if extra_roots:
        roots = list(roots) + [("extra-%d" % index, os.path.abspath(path))
                               for index, path in enumerate(extra_roots)]
    scanned_roots = []
    versions = []
    for host, root_path in roots:
        exists = os.path.isdir(root_path)
        root_record = {
            "host": host,
            "cache_root": root_path,
            "exists": exists,
            "package_dirs_found": 0,
            "versions_found": 0,
        }
        if exists:
            for scope_name in sorted(os.listdir(root_path)):
                scope_path = os.path.join(root_path, scope_name)
                if not os.path.isdir(scope_path):
                    continue
                candidates = []
                if scope_name == PLUGIN_DIR_NAME:
                    candidates.append(scope_path)
                else:
                    nested = os.path.join(scope_path, PLUGIN_DIR_NAME)
                    if os.path.isdir(nested):
                        candidates.append(nested)
                for package_dir in candidates:
                    root_record["package_dirs_found"] += 1
                    for version_name in sorted(os.listdir(package_dir)):
                        if not SEMVER_RE.match(version_name):
                            continue
                        version_path = os.path.join(package_dir, version_name)
                        if not os.path.isdir(version_path):
                            continue
                        info = _dir_info(version_path)
                        info.update({
                            "host": host,
                            "marketplace_or_scope": scope_name,
                            "version": version_name,
                        })
                        versions.append(info)
                        root_record["versions_found"] += 1
        scanned_roots.append(root_record)
    versions.sort(key=lambda item: (item["host"], item["version"]))
    return {
        "home": home,
        "scanned_roots": scanned_roots,
        "versions": versions,
        "version_count": len(versions),
        "by_host": {
            host: [item["version"] for item in versions
                   if item["host"] == host]
            for host, _path in roots
        },
        "scope_note": (
            "Local machine host plugin caches only; WSL and other "
            "environments are not included (§9.2 item 8 / §12 item 23). "
            "Directory last-modified time reflects installation/entry "
            "changes, not usage."),
    }


def ingest_reconciliation(project_root, since=None, until=None):
    project_root = os.path.abspath(project_root)
    ledger_path = os.path.join(project_root, ".governance",
                               "ledger-events.jsonl")
    store_ops_path = os.path.join(project_root, ".governance",
                                  "governance-store-ops.json")
    store_ops_writer_version_present = False
    if os.path.isfile(store_ops_path):
        try:
            payload = read_json(store_ops_path)
            for entry in (payload.get("operations") or {}).values():
                if isinstance(entry, dict) and (
                        "writer_version" in entry
                        or "writer" in entry):
                    store_ops_writer_version_present = True
                    break
            if not store_ops_writer_version_present:
                for entry in (payload.get("operations") or {}).values():
                    result = entry.get("result") if isinstance(
                        entry, dict) else None
                    if isinstance(result, dict) and result.get(
                            "writer_version"):
                        store_ops_writer_version_present = True
                        break
        except (OSError, ValueError):
            store_ops_writer_version_present = False
    base = {
        "state": None,
        "store_ops_writer_version_source_present":
            store_ops_writer_version_present,
        "since": since,
        "until": until,
        "writer_version_field": (
            "ingest payload writer_version / store_ops_writer_version / "
            "receipt_writer_version (if any), else 'unknown'"),
    }
    if not os.path.isfile(ledger_path):
        base.update({
            "state": "missing",
            "ledger_events_path": ledger_path,
            "reason": (
                "ledger-events.jsonl is absent on the 0.103.5 tree (D9 is "
                "not delivered); no ingest/reconciliation events exist, so "
                "the count is unavailable rather than 0"),
            "reconciliation_count_old_version": None,
            "by_writer_version": {},
            "ingest_total": None,
        })
        return base
    since_ts = parse_utc(since) if since else None
    until_ts = parse_utc(until) if until else None
    ingest_total = 0
    legacy_count = 0
    origin_counts = {}
    by_writer_version = {}
    events_total = 0
    corrupt = 0
    for line in read_text(ledger_path).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except ValueError:
            corrupt += 1
            continue
        events_total += 1
        if event.get("op") != "ingest":
            continue
        payload = event.get("payload") or {}
        recorded_at = event.get("recorded_at")
        if since_ts is not None or until_ts is not None:
            if not recorded_at:
                continue
            try:
                stamp = parse_utc(str(recorded_at))
            except ValueError:
                continue
            if since_ts is not None and stamp < since_ts:
                continue
            if until_ts is not None and stamp > until_ts:
                continue
        ingest_total += 1
        origin = payload.get("origin") or "unknown"
        origin_counts[origin] = origin_counts.get(origin, 0) + 1
        if origin != "legacy":
            continue
        legacy_count += 1
        writer_version = (
            payload.get("writer_version")
            or payload.get("store_ops_writer_version")
            or payload.get("receipt_writer_version")
            or event.get("writer_version")
            or "unknown")
        by_writer_version[str(writer_version)] = by_writer_version.get(
            str(writer_version), 0) + 1
    base.update({
        "state": "measured",
        "ledger_events_path": ledger_path,
        "ledger_events_sha256": sha256_file(ledger_path),
        "events_total": events_total,
        "corrupt_lines": corrupt,
        "ingest_total": ingest_total,
        "origin_counts": origin_counts,
        "reconciliation_count_old_version": legacy_count,
        "by_writer_version": by_writer_version,
        "window_note": (
            "Window is filtered by recorded_at (reconciliation run time); "
            "when since/until are None all recorded ingest events count."),
    })
    return base


def build_report(home=None, project_root=None, since=None, until=None,
                 extra_roots=None):
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "installed versions inventory + ingest reconciliation",
        "host_cache_scan": scan_host_caches(home, extra_roots),
        "reconciliation": ingest_reconciliation(
            project_root or ".", since, until),
    })
    return result


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 installed versions probe")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--home", default=None)
    parser.add_argument("--since", default=None)
    parser.add_argument("--until", default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    result = build_report(args.home, args.project_root, args.since,
                          args.until)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "versions": result["host_cache_scan"]["version_count"],
        "by_host": result["host_cache_scan"]["by_host"],
        "reconciliation_state": result["reconciliation"]["state"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
