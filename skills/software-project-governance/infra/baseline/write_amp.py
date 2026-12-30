"""E5 write-amplification probe (D0 item 4; T5 snapshot script productized).

Provides the reusable snapshot/diff primitives from T5
(``trials/t5/snap.py``) and an isolated-copy drill that measures at least
ten operations for every T5 operation class:

  evidence-append, review-record, lock acquire, lock amend, lock release,
  task-priority-analysis

The isolated copy is built from ``git archive HEAD`` + a copy of the real
``.governance`` tree with the T5 exclusions (incidents/, materials/,
lock dirs, ``*.lock`` files), then git-initialised so governance CLI
commands run against the copy only. The real repository is read-only; all
writes happen in the temp copy and are removed at the end.

Usage:
    python .../baseline/write_amp.py save --root <gov-dir> --out <snap.json>
    python .../baseline/write_amp.py diff --a <snap-a.json> --b <snap-b.json>
    python .../baseline/write_amp.py drill --project-root <repo> \
        --out <write-amp-baseline.json>
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    decode_output,
    ensure_console_utf8,
    read_json,
    read_text,
    run_capture,
    sha256_file,
    sha256_text,
    utc_now,
    write_json,
)

SCRIPT_VERSION = PROBE_VERSIONS["write_amp"]
SNAPSHOT_SCHEMA = "write-amp-snapshot/1"
DRILL_SCHEMA = "write-amp-drill/1"
EXCLUDED_TOP = {"incidents", "materials", ".governance-store-locks",
                ".execution-isolation-locks"}

EVD_ID_RE = re.compile(r"^EVD-\d+$")


def snapshot_tree(root, excluded_top=None):
    """Snapshot one tree: relpath -> [size, sha256] (T5 caliber)."""
    excluded_top = excluded_top if excluded_top is not None else EXCLUDED_TOP
    root = os.path.abspath(root)
    snapshot = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir != "." and rel_dir.split(os.sep)[0] in excluded_top:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(dirnames)
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace("\\", "/")
            snapshot[rel] = [os.path.getsize(path), sha256_file(path)]
    return snapshot


def snapshot_digest(snapshot):
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return sha256_text(canonical)


def save_snapshot(root, out_path):
    snapshot = snapshot_tree(root)
    payload = {
        "schema": SNAPSHOT_SCHEMA,
        "script_version": SCRIPT_VERSION,
        "created_at": utc_now(),
        "root": os.path.abspath(root),
        "files": len(snapshot),
        "bytes": sum(value[0] for value in snapshot.values()),
        "digest": snapshot_digest(snapshot),
        "snapshot": snapshot,
    }
    write_json(out_path, payload)
    return payload


def load_snapshot(path):
    payload = read_json(path)
    return payload.get("snapshot", payload)


def diff_snapshots(before, after):
    """Diff two snapshots into added/removed/changed + byte accounting."""
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(key for key in set(before) & set(after)
                     if before[key] != after[key])
    files = []
    for key in added:
        files.append({"path": key, "change": "added",
                      "before": 0, "after": after[key][0],
                      "delta": after[key][0], "sha_changed": True})
    for key in removed:
        files.append({"path": key, "change": "removed",
                      "before": before[key][0], "after": 0,
                      "delta": -before[key][0], "sha_changed": True})
    for key in changed:
        files.append({"path": key, "change": "changed",
                      "before": before[key][0], "after": after[key][0],
                      "delta": after[key][0] - before[key][0],
                      "sha_changed": before[key][1] != after[key][1]})
    added_bytes = sum(item["delta"] for item in files
                      if item["change"] == "added")
    removed_bytes = sum(-item["delta"] for item in files
                        if item["change"] == "removed")
    positive_bytes = sum(item["delta"] for item in files
                         if item["delta"] > 0)
    shrink_bytes = sum(-item["delta"] for item in files
                       if item["delta"] < 0)
    changed_old = sum(item["before"] for item in files
                      if item["change"] == "changed")
    changed_new = sum(item["after"] for item in files
                      if item["change"] == "changed")
    net_new = positive_bytes - shrink_bytes
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "added_bytes": added_bytes,
        "removed_bytes": removed_bytes,
        "changed_old_bytes": changed_old,
        "changed_new_bytes": changed_new,
        "positive_bytes": positive_bytes,
        "shrink_bytes": shrink_bytes,
        "net_new_bytes": net_new,
        "files": files,
    }


def print_diff(result):
    print("added: %d files, %d bytes" % (
        len(result["added"]), result["added_bytes"]))
    print("removed: %d files, %d bytes" % (
        len(result["removed"]), result["removed_bytes"]))
    print("changed: %d files, old=%d new=%d positive=%d shrink=%d" % (
        len(result["changed"]), result["changed_old_bytes"],
        result["changed_new_bytes"], result["positive_bytes"],
        result["shrink_bytes"]))
    print("net_new_bytes=%d" % result["net_new_bytes"])
    for item in result["files"]:
        mark = {"added": "+", "removed": "-", "changed": "~"}[
            item["change"]]
        print("  %s %s (%d -> %d, %+d)%s" % (
            mark, item["path"], item["before"], item["after"],
            item["delta"],
            " [sha changed]" if item["change"] == "changed"
            and item["sha_changed"] else ""))


def _safe_extract(tar_path, dest):
    with tarfile.open(tar_path) as archive:
        members = archive.getmembers()
        for member in members:
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise ValueError("unsafe tar member: %s" % member.name)
        try:
            archive.extractall(dest, filter="data")
        except TypeError:  # Python < 3.12 has no extraction filter kwarg
            archive.extractall(dest)


def build_isolated_copy(project_root, dest_root):
    """Extract HEAD tree + copy governance data (T5 exclusions)."""
    project_root = os.path.abspath(project_root)
    dest_root = os.path.abspath(dest_root)
    os.makedirs(dest_root, exist_ok=True)
    archive_path = os.path.join(dest_root, ".d0-archive.tar")
    outcome = run_capture(
        ["git", "archive", "--format=tar", "HEAD"], cwd=project_root,
        timeout=120)
    if outcome["exit_code"] != 0:
        raise RuntimeError("git archive failed: %s" % decode_output(
            outcome["stderr"])[:300])
    with open(archive_path, "wb") as handle:
        handle.write(outcome["stdout"])
    _safe_extract(archive_path, dest_root)
    os.remove(archive_path)
    src_gov = os.path.join(project_root, ".governance")
    dst_gov = os.path.join(dest_root, ".governance")
    if os.path.isdir(dst_gov):
        shutil.rmtree(dst_gov)
    os.makedirs(dst_gov, exist_ok=True)
    copied_files = 0
    copied_bytes = 0
    for dirpath, dirnames, filenames in os.walk(src_gov):
        rel = os.path.relpath(dirpath, src_gov)
        top = rel.split(os.sep)[0] if rel != "." else ""
        if top in EXCLUDED_TOP:
            dirnames[:] = []
            continue
        dirnames[:] = [name for name in dirnames if name not in EXCLUDED_TOP]
        target_dir = (os.path.join(dst_gov, rel) if rel != "."
                      else dst_gov)
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            if name.endswith(".lock"):
                continue
            source = os.path.join(dirpath, name)
            target = os.path.join(target_dir, name)
            shutil.copy2(source, target)
            copied_files += 1
            copied_bytes += os.path.getsize(target)
    git_env = {
        "GIT_AUTHOR_NAME": "D0 Probe",
        "GIT_AUTHOR_EMAIL": "d0-probe@example.invalid",
        "GIT_COMMITTER_NAME": "D0 Probe",
        "GIT_COMMITTER_EMAIL": "d0-probe@example.invalid",
    }
    env = dict(os.environ)
    env.update(git_env)
    for argv in (
            ["git", "init", "-q"],
            ["git", "add", "-A"],
            ["git", "-c", "commit.gpgsign=false", "commit", "-q",
             "-m", "D0 write-amp baseline"]):
        result = run_capture(argv, cwd=dest_root, timeout=120, env=env)
        if result["exit_code"] != 0:
            raise RuntimeError("git setup failed (%s): %s" % (
                " ".join(argv), decode_output(result["stderr"])[:300]))
    return {
        "dest_root": dest_root,
        "governance_copied_files": copied_files,
        "governance_copied_bytes": copied_bytes,
        "head": decode_output(run_capture(
            ["git", "rev-parse", "HEAD"], cwd=project_root,
            timeout=30)["stdout"]).strip(),
    }


def _client_path(copy_root):
    return os.path.join(
        copy_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py")


def _run_client(copy_root, argv, timeout=120):
    command = [sys.executable, _client_path(copy_root)] + list(argv)
    outcome = run_capture(command, cwd=copy_root, timeout=timeout)
    text = decode_output(outcome["stdout"])
    payload = None
    try:
        payload = json.loads(text)
    except ValueError:
        pass
    return {
        "argv": list(argv),
        "exit_code": outcome["exit_code"],
        "duration_ms": outcome["duration_ms"],
        "stdout_bytes": outcome["stdout_bytes"],
        "stdout_sha256": outcome["stdout_sha256"],
        "stderr_head": decode_output(outcome["stderr"])[:240],
        "json_ok": isinstance(payload, dict),
        "json_keys": (sorted(payload.keys())[:12]
                      if isinstance(payload, dict) else None),
        "client_error": (payload.get("error") if isinstance(payload, dict)
                         else None),
        "_stdout": text,
    }


def _public_run_record(run):
    return {key: value for key, value in run.items()
            if not key.startswith("_")}


def _compute_copies(diff, op_type):
    """Count independent record copies written on disk (T5 caliber)."""
    derived = set()
    if op_type == "task-priority-analysis":
        derived.add("tpa-last-run.json")
    copies = []
    for item in diff["files"]:
        path = item["path"]
        if path in derived:
            continue
        if item["change"] == "added" and item["after"] == 0:
            continue  # 0-byte lock scaffolding is not a record copy
        if item["change"] == "removed":
            continue
        if item["change"] == "changed" and not item["sha_changed"]:
            continue
        copies.append(path)
    return copies


def _main_record_bytes(diff, op_type):
    files = {item["path"]: item for item in diff["files"]}
    if op_type == "evidence-append":
        return max(0, files.get("evidence-log.md", {}).get("delta", 0))
    if op_type == "review-record":
        added = [item for item in diff["files"]
                 if item["change"] == "added"
                 and re.search(r"(?:^|/)review-[^/]*\.md$", item["path"])]
        return max([item["after"] for item in added] or [0])
    if op_type in ("locks-acquire", "locks-amend", "locks-release"):
        return abs(files.get("agent-locks.json", {}).get("delta", 0))
    if op_type == "task-priority-analysis":
        return max(0, files.get("evidence-log.md", {}).get("delta", 0))
    return 0


def measure_operation(before, after, op_type, index, run_info,
                      extra=None):
    diff = diff_snapshots(before, after)
    copies = _compute_copies(diff, op_type)
    main_bytes = _main_record_bytes(diff, op_type)
    ratio = (round(diff["positive_bytes"] / main_bytes, 3)
             if main_bytes > 0 else None)
    record = {
        "index": index,
        "op_type": op_type,
        "run": _public_run_record(run_info),
        "success": run_info["exit_code"] == 0,
        "files": diff["files"],
        "added_files": diff["added"],
        "removed_files": diff["removed"],
        "changed_files": diff["changed"],
        "positive_bytes": diff["positive_bytes"],
        "shrink_bytes": diff["shrink_bytes"],
        "net_new_bytes": diff["net_new_bytes"],
        "main_record_bytes": main_bytes,
        "copies": len(copies),
        "copy_paths": copies,
        "ratio_positive_to_main": ratio,
    }
    if extra:
        record.update(extra)
    return record


def _release_inherited_locks(copy_root):
    locks_path = os.path.join(copy_root, ".governance", "agent-locks.json")
    released = []
    if not os.path.isfile(locks_path):
        return released
    try:
        payload = read_json(locks_path)
    except (OSError, ValueError):
        return released
    for task_id in sorted((payload.get("active_tasks") or {}).keys()):
        run = _run_client(copy_root, ["locks-release", "--task", task_id])
        released.append({"task": task_id, "exit_code": run["exit_code"]})
    return released


def _remove_temp_tree(path):
    """Remove an isolated temp tree; clears read-only git object bits first."""
    if not os.path.isdir(path):
        return
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                os.chmod(os.path.join(dirpath, name), 0o700)
            except OSError:
                pass
    try:
        shutil.rmtree(path)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def _pick_tpa_tasks(copy_root, limit=10):
    """Pick existing task ids from plan-tracker without a RECO row today.

    Never fabricates synthetic task ids: if the plan tracker has fewer than
    ``limit`` ids, existing ids are repeated; an empty tracker is an error.
    """
    plan_path = os.path.join(copy_root, ".governance", "plan-tracker.md")
    evidence_path = os.path.join(copy_root, ".governance", "evidence-log.md")
    ids = []
    if os.path.isfile(plan_path):
        for line in read_text(plan_path).splitlines():
            match = re.search(r"\|\s*(?:P\d|\s*)?\s*\|?\s*"
                              r"((?:FEAT|FIX|REL|DOC|AUDIT|MAINT)-[0-9]+)\s*\|",
                              line)
            if match:
                candidate = match.group(1)
                if candidate not in ids:
                    ids.append(candidate)
    used_today = set()
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    if os.path.isfile(evidence_path):
        for line in read_text(evidence_path).splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) >= 8 and cells[0].startswith("RECO-") and \
                    cells[7] == today:
                used_today.add(cells[0][5:])
    picked = [task for task in ids if task not in used_today][:limit]
    if len(picked) < limit:
        for task in ids:
            if len(picked) >= limit:
                break
            if task not in picked:
                picked.append(task)
    if not picked:
        raise RuntimeError(
            "plan-tracker has no task ids for task-priority-analysis")
    base = list(picked)
    while len(picked) < limit:
        picked.append(base[len(picked) % len(base)])
    return picked[:limit]


def evd_line_statistics(gov_dir):
    """EVD row byte distribution over hot + archive/evidence files."""
    files = [os.path.join(gov_dir, "evidence-log.md")]
    archive_dir = os.path.join(gov_dir, "archive", "evidence")
    if os.path.isdir(archive_dir):
        for name in sorted(os.listdir(archive_dir)):
            if name.endswith(".md"):
                files.append(os.path.join(archive_dir, name))
    sizes = []
    machine_marked = 0
    total_rows = 0
    for path in files:
        if not os.path.isfile(path):
            continue
        for line in read_text(path).splitlines():
            if not line.strip().startswith("|"):
                continue
            cells = [
                cell.strip() for cell in line.strip().strip("|").split("|")]
            if cells and EVD_ID_RE.match(cells[0].lstrip(">").strip()):
                size = len(line.encode("utf-8"))
                sizes.append(size)
                total_rows += 1
                if "机器写入：governance-store" in line:
                    machine_marked += 1
    ordered = sorted(sizes)
    return {
        "scope": "hot evidence-log.md + archive/evidence/*.md EVD rows",
        "row_count": total_rows,
        "machine_marked_rows": machine_marked,
        "bytes_mean": round(sum(sizes) / len(sizes), 1) if sizes else None,
        "bytes_median": (ordered[len(ordered) // 2] if ordered else None),
        "bytes_p95": (ordered[int(len(ordered) * 0.95)] if ordered else None),
        "bytes_max": ordered[-1] if ordered else None,
        "bytes_min": ordered[0] if ordered else None,
    }


def _write_review_reports(reports_dir, repetitions):
    report_file_paths = []
    for index in range(repetitions):
        round_no = 10 + index
        path = os.path.join(
            reports_dir, "review-FEAT-143-R%d.md" % round_no)
        content = (
            "# Review FEAT-143 R%d (D0 write-amplification sample)\n\n"
            "结论：APPROVED_WITH_NOTES\n"
            "unresolved_blockers=0\n\n"
            "受控样本，用于 FEAT-143 D0 写放大探针（隔离副本）。\n"
            % round_no)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        report_file_paths.append(path)
    return report_file_paths


def _select_evidence_source(copy_root, reports_dir, report_file_paths):
    evidence_source = "docs/reviews/review-FEAT-086-DESIGN-R0.md"
    if not os.path.isfile(os.path.join(copy_root, evidence_source)):
        generated = {os.path.basename(path) for path in report_file_paths}
        matches = [
            name for name in sorted(os.listdir(reports_dir))
            if name.startswith("review-") and name.endswith(".md")
            and name not in generated]
        if matches:
            evidence_source = "docs/reviews/" + matches[0]
    return evidence_source


def _record_operation(copy_root, gov_dir, op_type, index, argv, timeout,
                      operations, failures, current, extra=None):
    run = _run_client(copy_root, argv, timeout=timeout)
    after = snapshot_tree(gov_dir)
    record = measure_operation(
        current, after, op_type, index, run, extra=extra)
    operations[op_type].append(record)
    if not record["success"]:
        failures.append({
            "op": op_type, "index": index, "client_error": run["client_error"],
            "stderr": run["stderr_head"]})
    return after


def _run_evidence_phase(copy_root, gov_dir, evidence_source, today,
                        repetitions, timeout, operations, failures, current):
    for index in range(repetitions):
        description = (
            "目标对齐：D0 写放大探针第 %d 次受控实测样本，验证 "
            "evidence-append 在隔离副本上的落盘字节、副本数与行长。"
            % (index + 1))
        basis = (
            "事实依据：FEAT-143 D0 隔离副本受控证据追加第 %d 次；"
            "验证机器行与回执落盘。" % (index + 1))
        argv = [
            "evidence-append", "--task", "FEAT-143", "--type", "验证",
            "--description", description, "--basis", basis,
            "--artifacts", evidence_source, "--gate", "G11",
            "--conclusion", "✅ 完成", "--date", today]
        run = _run_client(copy_root, argv, timeout=timeout)
        after = snapshot_tree(gov_dir)
        row_bytes = None
        if os.path.isfile(os.path.join(gov_dir, "evidence-log.md")):
            lines = [
                line for line in read_text(
                    os.path.join(gov_dir, "evidence-log.md")).splitlines()
                if line.strip().startswith("|")]
            if lines:
                row_bytes = len(lines[-1].encode("utf-8"))
        record = measure_operation(
            current, after, "evidence-append", index + 1, run,
            extra={"appended_row_bytes": row_bytes})
        operations["evidence-append"].append(record)
        if not record["success"]:
            failures.append({
                "op": "evidence-append", "index": index + 1,
                "client_error": run["client_error"],
                "stderr": run["stderr_head"]})
        current = after
    return current


def _run_review_phase(copy_root, gov_dir, report_file_paths, repetitions,
                      timeout, operations, failures, current):
    for index in range(repetitions):
        round_no = 10 + index
        argv = [
            "review-record", "--task", "FEAT-143", "--round",
            str(round_no), "--result", "APPROVED_WITH_NOTES",
            "--report", report_file_paths[index],
            "--reviewer", "Code Reviewer", "--record-only"]
        current = _record_operation(
            copy_root, gov_dir, "review-record", index + 1, argv, timeout,
            operations, failures, current)
    return current


def _run_lock_phase(copy_root, gov_dir, repetitions, timeout,
                    operations, failures, current):
    lock_tasks = ["FEAT-%d" % (150 + index)
                  for index in range(repetitions)]
    for index, task_id in enumerate(lock_tasks):
        target = "docs/reviews/d0-write-amp-target-%d.md" % index
        argv = [
            "agent-locks-acquire", "--task", task_id, "--files", target,
            "--expected-new", target, "--role", "Developer",
            "--description", "D0 write-amp probe acquire %d" % (index + 1)]
        current = _record_operation(
            copy_root, gov_dir, "locks-acquire", index + 1, argv, timeout,
            operations, failures, current)
    for index, task_id in enumerate(lock_tasks):
        argv = [
            "locks-amend", "--task", task_id, "--reason",
            "D0 write-amp probe amend %d" % (index + 1),
            "--extend-by", "60"]
        current = _record_operation(
            copy_root, gov_dir, "locks-amend", index + 1, argv, timeout,
            operations, failures, current)
    for index, task_id in enumerate(lock_tasks):
        argv = ["locks-release", "--task", task_id]
        current = _record_operation(
            copy_root, gov_dir, "locks-release", index + 1, argv, timeout,
            operations, failures, current)
    return current


def _run_tpa_phase(copy_root, gov_dir, repetitions, timeout,
                   operations, failures, current):
    for index, task_id in enumerate(_pick_tpa_tasks(copy_root, repetitions)):
        argv = [
            "task-priority-analysis", "--evidence-task", task_id,
            "--force", "--format", "json"]
        current = _record_operation(
            copy_root, gov_dir, "task-priority-analysis", index + 1, argv,
            timeout, operations, failures, current,
            extra={"evidence_task": task_id})
    return current


def run_drill(project_root, keep_copy=False, timeout=120, repetitions=10):
    """Repeated isolated-copy drill (default >=10 operations per T5 class)."""
    project_root = os.path.abspath(project_root)
    temp_root = tempfile.mkdtemp(prefix="spg-feat143-write-amp-")
    copy_root = os.path.join(temp_root, "repo")
    try:
        build_info = build_isolated_copy(project_root, copy_root)
        gov_dir = os.path.join(copy_root, ".governance")
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        reports_dir = os.path.join(copy_root, "docs", "reviews")
        os.makedirs(reports_dir, exist_ok=True)
        report_file_paths = _write_review_reports(reports_dir, repetitions)
        inherited_releases = _release_inherited_locks(copy_root)
        evidence_source = _select_evidence_source(
            copy_root, reports_dir, report_file_paths)
        baseline_snapshot = snapshot_tree(gov_dir)
        operations = {
            "evidence-append": [],
            "review-record": [],
            "locks-acquire": [],
            "locks-amend": [],
            "locks-release": [],
            "task-priority-analysis": [],
        }
        failures = []
        current = baseline_snapshot
        current = _run_evidence_phase(
            copy_root, gov_dir, evidence_source, today, repetitions, timeout,
            operations, failures, current)
        current = _run_review_phase(
            copy_root, gov_dir, report_file_paths, repetitions, timeout,
            operations, failures, current)
        current = _run_lock_phase(
            copy_root, gov_dir, repetitions, timeout, operations, failures,
            current)
        current = _run_tpa_phase(
            copy_root, gov_dir, repetitions, timeout, operations, failures,
            current)
        summary = _summarize_operations(operations)
        result = common_record(SCRIPT_VERSION)
        result.update({
            "instrument": "E5 write-amplification probe (T5 productized)",
            "schema_drill": DRILL_SCHEMA,
            "mode": "isolated_copy_drill",
            "project_root": project_root,
            "copy_build": build_info,
            "inherited_lock_releases": inherited_releases,
            "baseline_snapshot": {
                "files": len(baseline_snapshot),
                "bytes": sum(item[0] for item in baseline_snapshot.values()),
                "digest": snapshot_digest(baseline_snapshot),
            },
            "final_snapshot": {
                "files": len(current),
                "bytes": sum(item[0] for item in current.values()),
                "digest": snapshot_digest(current),
            },
            "operations": operations,
            "summary": summary,
            "failures": failures,
            "evd_line_statistics": evd_line_statistics(
                os.path.join(project_root, ".governance")),
            "definitions": {
                "copies": (
                    "Each file whose SHA changed (same-size snapshot pointer "
                    "included) or was newly added with >0 bytes counts as one "
                    "independent record copy; 0-byte lock scaffolding files "
                    "are excluded; task-priority-analysis excludes the "
                    "derived tpa-last-run.json cache."),
                "main_record_bytes": (
                    "evidence-append/review-record/tpa: primary ledger row or "
                    "archived report bytes; locks: absolute agent-locks.json "
                    "delta."),
                "positive_bytes": (
                    "sum of positive byte deltas on changed files + added "
                    "file bytes; shrink_bytes is negative deltas."),
                "ratio_positive_to_main": (
                    "positive_bytes / main_record_bytes (only when main > 0)."),
            },
        })
        if not keep_copy:
            _remove_temp_tree(temp_root)
            result["cleanup"] = {
                "removed": not os.path.exists(temp_root),
                "temp_root": temp_root}
        else:
            result["cleanup"] = {"removed": False, "temp_root": temp_root}
        return result
    except Exception:
        if not keep_copy:
            _remove_temp_tree(temp_root)
        raise


def _summarize_operations(operations):
    summary = {}
    for op_type, records in operations.items():
        successes = [item for item in records if item["success"]]
        net = [item["net_new_bytes"] for item in successes]
        positive = [item["positive_bytes"] for item in successes]
        copies = [item["copies"] for item in successes]
        ratios = [item["ratio_positive_to_main"] for item in successes
                  if item["ratio_positive_to_main"] is not None]
        main_bytes = [item["main_record_bytes"] for item in successes]
        entry = {
            "attempted": len(records),
            "succeeded": len(successes),
            "failed": len(records) - len(successes),
            "net_new_bytes": {
                "min": min(net) if net else None,
                "max": max(net) if net else None,
                "mean": round(sum(net) / len(net), 2) if net else None,
                "samples": net,
            },
            "positive_bytes": {
                "min": min(positive) if positive else None,
                "max": max(positive) if positive else None,
                "mean": (round(sum(positive) / len(positive), 2)
                         if positive else None),
            },
            "main_record_bytes": {
                "min": min(main_bytes) if main_bytes else None,
                "max": max(main_bytes) if main_bytes else None,
                "mean": (round(sum(main_bytes) / len(main_bytes), 2)
                         if main_bytes else None),
            },
            "copies": copies,
            "copies_min": min(copies) if copies else None,
            "copies_max": max(copies) if copies else None,
            "ratio_positive_to_main": {
                "min": min(ratios) if ratios else None,
                "max": max(ratios) if ratios else None,
                "mean": (round(sum(ratios) / len(ratios), 3)
                         if ratios else None),
            },
        }
        if op_type == "evidence-append":
            row_sizes = [item.get("appended_row_bytes") for item in successes
                         if item.get("appended_row_bytes") is not None]
            entry["appended_row_bytes"] = {
                "min": min(row_sizes) if row_sizes else None,
                "max": max(row_sizes) if row_sizes else None,
                "mean": (round(sum(row_sizes) / len(row_sizes), 1)
                         if row_sizes else None),
                "samples": row_sizes,
            }
        summary[op_type] = entry
    return summary


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 write amplification probe")
    sub = parser.add_subparsers(dest="command", required=True)

    snap_save = sub.add_parser("save", help="save a snapshot of a tree")
    snap_save.add_argument("--root", required=True)
    snap_save.add_argument("--out", required=True)

    snap_diff = sub.add_parser("diff", help="diff two snapshot files")
    snap_diff.add_argument("--a", required=True)
    snap_diff.add_argument("--b", required=True)
    snap_diff.add_argument("--json", action="store_true")

    drill = sub.add_parser("drill", help="isolated-copy repeated drill")
    drill.add_argument("--project-root", required=True)
    drill.add_argument("--out", required=True)
    drill.add_argument("--keep-copy", action="store_true")
    drill.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if args.command == "save":
        payload = save_snapshot(args.root, args.out)
        print(json.dumps({"out": os.path.abspath(args.out),
                          "files": payload["files"],
                          "bytes": payload["bytes"],
                          "digest": payload["digest"]},
                         ensure_ascii=False))
        return 0
    if args.command == "diff":
        result = diff_snapshots(load_snapshot(args.a), load_snapshot(args.b))
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print_diff(result)
        return 0
    result = run_drill(args.project_root, keep_copy=args.keep_copy,
                       timeout=args.timeout)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "failures": len(result["failures"]),
        "summary": {op: {
            "succeeded": item["succeeded"],
            "copies_min": item["copies_min"],
            "copies_max": item["copies_max"],
            "net_mean": item["net_new_bytes"]["mean"]}
            for op, item in result["summary"].items()},
    }, ensure_ascii=False))
    return 0 if not result["failures"] else 1


if __name__ == "__main__":
    sys.exit(main())
