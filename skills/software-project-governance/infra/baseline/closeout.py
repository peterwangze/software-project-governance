"""Read-only closeout probe (D0 item 7; architecture §10.4 / §7.6).

Reports, without writing anything to the target tree:

* local ``master`` vs ``origin/master`` full commit ids and equality
  (closeout step 3);
* current-round temp branch refs and registered temp files, with merged /
  unmerged status and registered disposition (§10.4 step 4; G8 pre-closeout
  reading);
* a discovery scan: files created after the version start timestamp that
  are outside the hard-exclusion list and not registered to the closeout
  temp list (§7.6). The denominator rule is declared in the output; the
  discovery reading is separate from the G8 residual count until D8 fixes
  the denominator.

Usage:
    python .../baseline/closeout.py probe --project-root <repo> \
        --register <closeout-register.json> \
        --since 2026-12-30T04:37:51Z --out <closeout-probe.json>
"""

from __future__ import annotations

import argparse
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    decode_output,
    ensure_console_utf8,
    parse_utc,
    read_json,
    run_capture,
    sha256_file,
    utc_from_timestamp,
    write_json,
)

SCRIPT_VERSION = PROBE_VERSIONS["closeout"]

HARD_EXCLUSION_DIRS = (
    ".governance/materials",
    ".governance/incidents",
    ".governance/authority-ledger",
    ".governance/archive",
    ".governance/change-triage",
    ".governance/corrections",
    ".governance/review-evidence",
    ".governance/primary-review-evidence",
    ".governance/loop-evidence",
    ".governance/qa-artifacts",
    ".governance/ledger-snapshots",
    "EarthOnlineGameMaster",
)

HARD_EXCLUSION_TOP_FILES = {
    ".governance/plan-tracker.md",
    ".governance/evidence-log.md",
    ".governance/decision-log.md",
    ".governance/risk-log.md",
    ".governance/pending-questions.json",
    ".governance/loop-event-log.jsonl",
    ".governance/plan-tracker.md.ops.jsonl",
    ".governance/enforcement-log.jsonl",
    ".governance/premise-events.jsonl",
    ".governance/pending-audits19-receipt.jsonl",
    ".governance/ledger-events.jsonl",
}


def _git(project_root, argv, timeout=30):
    outcome = run_capture(["git"] + list(argv), cwd=project_root,
                          timeout=timeout)
    return {
        "argv": ["git"] + list(argv),
        "exit_code": outcome["exit_code"],
        "stdout": decode_output(outcome["stdout"]).strip(),
        "stderr": decode_output(outcome["stderr"]).strip()[:300],
    }


def compare_master(project_root):
    project_root = os.path.abspath(project_root)
    local = _git(project_root, ["rev-parse", "--verify",
                               "refs/heads/master"])
    remote = _git(project_root, ["ls-remote", "--exit-code", "origin",
                                 "refs/heads/master"])
    current = _git(project_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    local_sha = local["stdout"] if local["exit_code"] == 0 else None
    remote_sha = None
    if remote["exit_code"] == 0 and remote["stdout"]:
        remote_sha = remote["stdout"].split()[0]
    return {
        "local_master": local_sha,
        "origin_master": remote_sha,
        "equal": (local_sha is not None and remote_sha is not None
                  and local_sha == remote_sha),
        "current_branch": (current["stdout"]
                           if current["exit_code"] == 0 else None),
        "local_error": (local["stderr"] if local["exit_code"] != 0
                        else None),
        "remote_error": (remote["stderr"] if remote["exit_code"] != 0
                         else None),
        "note": (
            "Closeout step 3 compares local master with origin/master; this "
            "probe is read-only and does not fetch, merge or compare the "
            "current work branch."),
    }


def _branch_refs(project_root):
    local = _git(project_root, [
        "for-each-ref",
        "--format=%(refname)|%(objectname)|%(creatordate:iso8601)",
        "refs/heads"])
    remote = _git(project_root, [
        "for-each-ref",
        "--format=%(refname)|%(objectname)|%(creatordate:iso8601)",
        "refs/remotes"])
    branches = []
    for scope, outcome in (("local", local), ("remote", remote)):
        if outcome["exit_code"] != 0:
            continue
        for line in outcome["stdout"].splitlines():
            parts = line.split("|")
            if len(parts) < 3:
                continue
            ref, sha, creatordate = parts[0], parts[1], parts[2]
            if scope == "local":
                name = ref[len("refs/heads/"):] if ref.startswith(
                    "refs/heads/") else ref
            else:
                name = ref[len("refs/remotes/"):] if ref.startswith(
                    "refs/remotes/") else ref
                if name.endswith("/HEAD"):
                    continue
            branches.append({
                "scope": scope,
                "ref": ref,
                "name": name,
                "sha": sha,
                "creatordate_iso": creatordate,
            })
    return branches


def _merged_into(project_root, sha, target="origin/master"):
    outcome = _git(project_root, ["merge-base", "--is-ancestor", sha,
                                  target])
    if outcome["exit_code"] == 0:
        return True
    if outcome["exit_code"] == 1:
        return False
    return None


def branch_inventory(project_root, register=None):
    register = register or {}
    round_names = list(register.get("round_branches") or [])
    dispositions = register.get("branch_dispositions") or {}
    branches = _branch_refs(project_root)
    for branch in branches:
        branch["in_round_register"] = branch["name"] in round_names
        branch["merged_into_origin_master"] = _merged_into(
            project_root, branch["sha"])
    local_by_name = {b["name"]: b for b in branches
                     if b["scope"] == "local"}
    remote_by_name = {b["name"]: b for b in branches
                      if b["scope"] == "remote"}
    round_entries = []
    for name in round_names:
        local = local_by_name.get(name)
        remote = remote_by_name.get("origin/" + name)
        present = bool(local or remote)
        merged = None
        if local:
            merged = local["merged_into_origin_master"]
        elif remote:
            merged = remote["merged_into_origin_master"]
        disposition = dispositions.get(name)
        residual = bool(present and not merged and not disposition)
        round_entries.append({
            "name": name,
            "exists_local": bool(local),
            "exists_remote_origin": bool(remote),
            "sha_local": local["sha"] if local else None,
            "sha_remote": remote["sha"] if remote else None,
            "merged_into_origin_master": merged,
            "disposition": disposition,
            "unmerged_without_disposition": bool(
                present and merged is False and not disposition),
            "counted_in_g8_residual": residual,
        })
    other = [b for b in branches
             if not b["in_round_register"] and b["name"] != "master"
             and not (b["scope"] == "remote"
                      and b["name"] in ("origin/master",))]
    return {
        "round_branches": round_entries,
        "round_branch_register_count": len(round_names),
        "round_branches_present": sum(
            1 for item in round_entries if item["exists_local"]
            or item["exists_remote_origin"]),
        "unmerged_without_disposition": sum(
            1 for item in round_entries
            if item["unmerged_without_disposition"]),
        "g8_residual_branch_refs": sum(
            1 for item in round_entries if item["counted_in_g8_residual"]),
        "other_branches": other,
        "note": (
            "creatordate is the branch tip commit date, not branch creation "
            "time; round membership comes from the registered closeout "
            "list (§10.4), not inferred from dates."),
    }


def _registered_temp_matches(project_root, register):
    prefixes = list(register.get("temp_path_prefixes") or [])
    explicit = list(register.get("temp_files") or [])
    existing = []
    for rel in explicit:
        path = os.path.join(project_root, *rel.split("/"))
        if os.path.exists(path):
            existing.append({
                "path": rel, "bytes": (os.path.getsize(path)
                                       if os.path.isfile(path) else None),
                "kind": "file" if os.path.isfile(path) else "dir"})
    for prefix in prefixes:
        prefix_norm = prefix.replace("\\", "/").rstrip("/")
        base = os.path.join(project_root, *prefix_norm.split("/"))
        if os.path.isfile(base):
            existing.append({
                "path": prefix_norm, "bytes": os.path.getsize(base),
                "kind": "file"})
        elif os.path.isdir(base):
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    path = os.path.join(dirpath, name)
                    existing.append({
                        "path": os.path.relpath(
                            path, project_root).replace("\\", "/"),
                        "bytes": os.path.getsize(path),
                        "kind": "file"})
    return {
        "register_temp_path_prefixes": prefixes,
        "register_temp_files": explicit,
        "existing_registered_temp_entries": existing,
        "registered_temp_residual_count": len(existing),
        "note": (
            "Registered temp list is declared in the closeout register; "
            "this D0 probe does not register or delete any path."),
    }


def _is_hard_excluded_file(rel):
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    if rel in HARD_EXCLUSION_TOP_FILES:
        return True
    if rel.startswith(".governance/"):
        sub = rel[len(".governance/"):]
        if sub.startswith(".write-guard-") or sub.startswith(
                ".index.sqlite") or sub.startswith("ledger-snapshots"):
            return True
    base = os.path.basename(rel).lower()
    if "review" in base and "workorder" not in base:
        return True
    return False


def _is_hard_excluded_dir(rel):
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    for excluded in HARD_EXCLUSION_DIRS:
        if rel == excluded or rel.startswith(excluded + "/"):
            return True
    return False


def _creation_timestamp(stat):
    # POSIX caveat: without st_birthtime this falls back to st_ctime (inode
    # metadata-change time, not creation time); discovery_scan discloses the
    # source via ``time_source`` and the note.
    if hasattr(stat, "st_birthtime"):
        return stat.st_birthtime, "st_birthtime"
    return stat.st_ctime, "st_ctime"


def discovery_scan(project_root, since_iso, register=None, now=None):
    project_root = os.path.abspath(project_root)
    register = register or {}
    since_ts = parse_utc(since_iso)
    registered_prefixes = [p.rstrip("/") for p in (
        register.get("temp_path_prefixes") or [])] + list(
        register.get("temp_files") or [])
    work_prefixes = list(register.get("work_product_prefixes") or [])
    entries = []
    hard_excluded_new = 0
    skipped_dirs = []
    time_source = None
    for dirpath, dirnames, filenames in os.walk(project_root):
        rel_dir = os.path.relpath(dirpath, project_root)
        rel_dir_posix = ("" if rel_dir == "." else rel_dir.replace("\\", "/"))
        keep_dirs = []
        for name in dirnames:
            child = (rel_dir_posix + "/" + name) if rel_dir_posix else name
            if name == ".git":
                skipped_dirs.append(child)
                continue
            if _is_hard_excluded_dir(child):
                skipped_dirs.append(child)
                continue
            keep_dirs.append(name)
        dirnames[:] = sorted(keep_dirs)
        for name in filenames:
            rel = (rel_dir_posix + "/" + name) if rel_dir_posix else name
            if _is_hard_excluded_file(rel):
                # Count only hard-excluded files whose creation is in-window
                # when they are cheap to stat.
                try:
                    stat = os.stat(os.path.join(dirpath, name))
                    created, source = _creation_timestamp(stat)
                    if created >= since_ts:
                        hard_excluded_new += 1
                except OSError:
                    pass
                continue
            path = os.path.join(dirpath, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            created, source = _creation_timestamp(stat)
            time_source = time_source or source
            if created < since_ts:
                continue
            registered = any(
                rel == prefix or rel.startswith(prefix.rstrip("/") + "/")
                for prefix in registered_prefixes)
            hint = None
            if any(rel.startswith(prefix) for prefix in work_prefixes):
                hint = ("FEAT-143 work-order product deliverable (not a "
                        "temporary file; not registered as temp)")
            elif rel.startswith(".governance/"):
                hint = ("new top-level governance runtime file; coordinator "
                        "to trace its writer/source (not auto-delete)")
            elif registered:
                hint = "registered temp file"
            else:
                hint = ("unregistered new file outside hard exclusion; "
                        "coordinator to trace source and register/keep")
            entries.append({
                "path": rel,
                "bytes": stat.st_size,
                "created_utc": utc_from_timestamp(created),
                "mtime_utc": utc_from_timestamp(stat.st_mtime),
                "sha256": sha256_file(path),
                "registered_temp": registered,
                "source_hint": hint,
            })
    entries.sort(key=lambda item: item["path"])
    return {
        "since": since_iso,
        "time_source": time_source or "unknown",
        "denominator_rule": (
            "Discovery denominator = all files created after the version "
            "start timestamp outside the §7.6 hard-exclusion list (including "
            "current work-order deliverables and source-unknown files). "
            "The discovery reading is separate from the G8 residual count; "
            "merging into G8 requires a fixed denominator (D8/§9.2)."),
        "files_created_after_since_outside_hard_exclusion": len(entries),
        "registered_temp_paths_existing": sum(
            1 for item in entries if item["registered_temp"]),
        "unregistered_files": sum(
            1 for item in entries if not item["registered_temp"]),
        "hard_excluded_new_files_skipped": hard_excluded_new,
        "pruned_directories": skipped_dirs,
        "files": entries,
        "source_hint_counts": {
            "feat143_work_order": sum(
                1 for item in entries
                if item["source_hint"].startswith("FEAT-143")),
            "governance_runtime": sum(
                1 for item in entries
                if item["source_hint"].startswith("new top-level")),
            "registered_temp": sum(
                1 for item in entries if item["registered_temp"]),
            "unknown": sum(
                1 for item in entries
                if item["source_hint"].startswith("unregistered")),
        },
        "notes": (
            "Files created after the version start are listed, never "
            "deleted or modified by the probe. On Windows st_ctime is the "
            "creation time; on POSIX a fallback st_ctime is metadata-change "
            "time and is disclosed by time_source."),
    }


def build_closeout_report(project_root, register_path=None,
                          since_iso="2026-12-30T04:37:51Z"):
    project_root = os.path.abspath(project_root)
    register = read_json(register_path) if register_path else {}
    # The register's declared version start wins over the CLI default so a
    # reused register filters discovery by its own version window.
    effective_since = register.get("version_start") or since_iso
    master = compare_master(project_root)
    branches = branch_inventory(project_root, register)
    temp_files = _registered_temp_matches(project_root, register)
    discovery = discovery_scan(project_root, effective_since, register)
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "read-only closeout probe",
        "project_root": project_root,
        "register": {
            "path": os.path.abspath(register_path) if register_path
            else None,
            "version": register.get("version"),
            "version_start": effective_since,
        },
        "master_comparison": master,
        "branches": branches,
        "temp_files": temp_files,
        "discovery_scan": discovery,
        "g8_precloseout_reading": {
            "registered_branch_refs_present": branches[
                "round_branches_present"],
            "unmerged_without_disposition": branches[
                "unmerged_without_disposition"],
            "registered_temp_residual_count": temp_files[
                "registered_temp_residual_count"],
            "residual_count_under_definition": (
                branches["g8_residual_branch_refs"]
                + temp_files["registered_temp_residual_count"]),
            "note": (
                "Pre-closeout snapshot on 0.103.5/0.104.0 mid-slice; the "
                "official G8 first reading is taken at 0.104.0 closeout "
                "after cleanup."),
        },
    })
    return result


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 read-only closeout probe")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--register", default=None)
    # Frozen 0.104.0 slice start default; register.version_start (when the
    # register provides it) takes precedence in build_closeout_report.
    parser.add_argument("--since", default="2026-12-30T04:37:51Z")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    result = build_closeout_report(
        args.project_root, args.register, args.since)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "master_equal": result["master_comparison"]["equal"],
        "local_master": result["master_comparison"]["local_master"],
        "origin_master": result["master_comparison"]["origin_master"],
        "g8_precloseout": result["g8_precloseout_reading"],
        "discovery_files": result["discovery_scan"][
            "files_created_after_since_outside_hard_exclusion"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
