"""D11 (FEAT-148) write-slimming probe — E5/E6 baseline and after readings.

Reuses the D0 write-amplification snapshot/diff primitives and the E6
same-caliber growth measurement, but builds the isolated copy from the
*working tree* (``git archive HEAD`` cannot see uncommitted slices) and adds
the D11-specific operation classes:

  * evidence-append minimal samples (same payload shape as D0/T5);
  * evidence-append large-body samples (structured fact JSON + command
    output > the D11 1,024 B field threshold);
  * lock acquire -> amend -> release (lock receipt copies + ops ledger);
  * write-guard CLI runs on an unchanged tree (zero-hit observation rows).

Outputs a JSON payload with per-operation samples, summaries and E5/E6
readings. ``--baseline <json>`` compares an after run against a recorded
baseline on the same instrument.

Usage:
    python .../baseline/d11_probe.py --project-root <repo> --out <json>
    python .../baseline/d11_probe.py --project-root <repo> --out after.json \
        --baseline baseline.json
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import json
import os
import shutil
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    decode_output,
    read_json,
    read_text,
    run_capture,
    utc_now,
    write_json,
)
from baseline import write_amp  # noqa: E402

SCRIPT_VERSION = "baseline/d11_probe.py@0.105.0-d11.1"
DRILL_SCHEMA = "d11-probe/1"

#: Source-tree exclusions for the isolated working-tree copy (the probe
#: only needs the plugin source + the governance hot files).
EXCLUDED_DIR_NAMES = {
    ".git", ".governance", "__pycache__", "node_modules", ".venv", "venv",
    "dist", "build", ".pytest_cache", ".mypy_cache",
}
EXCLUDED_GOVERNANCE_DIRS = {
    "materials", "incidents", "archive", "qa-artifacts", "loop-evidence",
    ".governance-store-locks", ".execution-isolation-locks", "change-triage",
    "baselines.json", "primary-review-evidence",
}


def _ignore_source_dir(directory, names):
    return [name for name in names if name in EXCLUDED_DIR_NAMES]


def build_working_copy(project_root, dest_root):
    """Copy the working tree (incl. uncommitted changes) into *dest_root*."""
    project_root = os.path.abspath(project_root)
    dest_root = os.path.abspath(dest_root)
    os.makedirs(dest_root, exist_ok=True)

    def _ignore(directory, names):
        return [name for name in names if name in EXCLUDED_DIR_NAMES]

    for name in sorted(os.listdir(project_root)):
        if name in EXCLUDED_DIR_NAMES:
            continue
        source = os.path.join(project_root, name)
        target = os.path.join(dest_root, name)
        if os.path.isdir(source):
            shutil.copytree(source, target, ignore=_ignore,
                            symlinks=False)
        else:
            shutil.copy2(source, target)

    # Governance hot files only (skip heavy local evidence/material trees).
    src_gov = os.path.join(project_root, ".governance")
    dst_gov = os.path.join(dest_root, ".governance")
    os.makedirs(dst_gov, exist_ok=True)
    copied = 0
    for name in sorted(os.listdir(src_gov)):
        source = os.path.join(src_gov, name)
        if os.path.isdir(source):
            continue
        if name.endswith(".lock") or name.startswith("."):
            if name not in (".write-guard-state.json",
                            ".write-guard-deferred-ledger.jsonl",
                            ".write-guard-violations.json"):
                continue
        shutil.copy2(source, os.path.join(dst_gov, name))
        copied += 1

    git_env = {
        "GIT_AUTHOR_NAME": "D11 Probe",
        "GIT_AUTHOR_EMAIL": "d11-probe@example.invalid",
        "GIT_COMMITTER_NAME": "D11 Probe",
        "GIT_COMMITTER_EMAIL": "d11-probe@example.invalid",
    }
    env = dict(os.environ)
    env.update(git_env)
    for argv in (
            ["git", "init", "-q"],
            ["git", "add", "-A"],
            ["git", "-c", "commit.gpgsign=false", "commit", "-q",
             "-m", "D11 probe baseline"]):
        result = run_capture(argv, cwd=dest_root, timeout=180, env=env)
        if result["exit_code"] != 0:
            raise RuntimeError("git setup failed (%s): %s" % (
                " ".join(argv), decode_output(result["stderr"])[:300]))
    return {
        "dest_root": dest_root,
        "governance_copied_files": copied,
        "head": decode_output(run_capture(
            ["git", "rev-parse", "HEAD"], cwd=project_root,
            timeout=30)["stdout"]).strip() if os.path.isdir(
                os.path.join(project_root, ".git")) else "working-tree",
    }


def _client_path(copy_root):
    return os.path.join(
        copy_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py")


def _run_client(copy_root, argv, timeout=120, env_extra=None):
    command = [sys.executable, _client_path(copy_root)] + list(argv)
    outcome = run_capture(command, cwd=copy_root, timeout=timeout,
                          env=env_extra)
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
        "stderr_head": decode_output(outcome["stderr"])[:240],
        "json_ok": isinstance(payload, dict),
        "client_error": (payload.get("error") if isinstance(payload, dict)
                         else None),
    }


def _snapshot(gov_dir):
    # D11 external bodies live under materials/<task>/artifacts/; the D0
    # snapshot excludes materials/, so lift that exclusion for this probe to
    # measure the real total disk footprint and file copies.
    excluded = set(write_amp.EXCLUDED_TOP)
    excluded.discard("materials")
    return write_amp.snapshot_tree(gov_dir, excluded_top=excluded)


def _measure(before, after, op_type, index, run_info, extra=None):
    diff = write_amp.diff_snapshots(before, after)
    copies = write_amp._compute_copies(diff, op_type)
    main_bytes = write_amp._main_record_bytes(diff, op_type)
    record = {
        "index": index,
        "op_type": op_type,
        "run": run_info,
        "success": run_info["exit_code"] == 0,
        "files": diff["files"],
        "positive_bytes": diff["positive_bytes"],
        "shrink_bytes": diff["shrink_bytes"],
        "net_new_bytes": diff["net_new_bytes"],
        "main_record_bytes": main_bytes,
        "copies": len(copies),
        "copy_paths": copies,
        "ratio_positive_to_main": (
            round(diff["positive_bytes"] / main_bytes, 3)
            if main_bytes > 0 else None),
    }
    if extra:
        record.update(extra)
    return record


def _ops_ledger_stats(gov_dir):
    path = os.path.join(gov_dir, "governance-store-ops.json")
    if not os.path.isfile(path):
        return {"entries": 0, "lock_entries": 0, "lock_share_pct": 0.0}
    data = read_json(path)
    ops = data.get("operations") or {}
    lock_cmds = ("locks-amend", "locks-release", "locks-extend",
                 "locks-acquire", "agent-locks-acquire")
    lock_entries = sum(
        1 for entry in ops.values()
        if isinstance(entry, dict) and entry.get("command") in lock_cmds)
    total = len(ops)
    return {
        "entries": total,
        "lock_entries": lock_entries,
        "lock_share_pct": round(100.0 * lock_entries / total, 2)
        if total else 0.0,
    }


def _deferred_ledger_stats(gov_dir):
    path = os.path.join(gov_dir, ".write-guard-deferred-ledger.jsonl")
    stats = {
        "exists": os.path.isfile(path),
        "rows": 0,
        "observation_rows": 0,
        "zero_hit_observation_rows": 0,
        "deferred_hit_rows": 0,
    }
    if not stats["exists"]:
        return stats
    for line in read_text(path).splitlines():
        if not line.strip():
            continue
        stats["rows"] += 1
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        kind = entry.get("kind")
        if kind == "observation_face":
            stats["observation_rows"] += 1
            if entry.get("hits") == 0 and entry.get("fired") == 0:
                stats["zero_hit_observation_rows"] += 1
        elif kind == "deferred_hit":
            stats["deferred_hit_rows"] += 1
    return stats


def _evidence_log_bytes(gov_dir):
    path = os.path.join(gov_dir, "evidence-log.md")
    return os.path.getsize(path) if os.path.isfile(path) else 0


def _evidence_rows(gov_dir):
    path = os.path.join(gov_dir, "evidence-log.md")
    rows = []
    if not os.path.isfile(path):
        return rows
    for line in read_text(path).splitlines():
        if line.strip().startswith("| EVD-"):
            rows.append(line)
    return rows


def _added_evd_rows(before_rows, after_rows):
    known = set(before_rows)
    return [row for row in after_rows if row not in known]


def _minimal_payload(index, today):
    description = (
        "目标对齐：D11 E5 写放大探针第 %d 次最小合规样本，验证 "
        "evidence-append 在隔离副本上的落盘字节、副本数与新增行长度。"
        % (index + 1))
    basis = (
        "事实依据：FEAT-148 D11 隔离副本受控证据追加第 %d 次；"
        "验证机器行与回执落盘。" % (index + 1))
    return description, basis


def _large_payload(index, today):
    log_text = ("command-output-line-" * 120) + ("尾部输出校验 %d" % index)
    facts = {
        "commands": [{
            "cmd": "python -m unittest discover -s tests",
            "exit_code": 0,
            "summary": "D11 large body probe run %d all tests passed" % index,
            "log_path": "materials/FEAT-148/raw/probe-log-%d.txt" % index,
        }],
        "files_changed": [
            "skills/software-project-governance/infra/evidence_body.py",
            "skills/software-project-governance/infra/governance_store.py",
        ],
        "diff_summary": (
            "D11 large-body probe sample %d: external evidence body "
            "carrying a structured fact JSON plus command output excerpt "
            "exceeding the 1,024 byte field threshold." % index),
        "review": {
            "applicability": "REQUIRED",
            "conclusion": "APPROVED_WITH_NOTES",
            "reviewer": "Code Reviewer",
        },
    }
    description = (
        "目标对齐：D11 E5/E6 大正文样本第 %d 次——验证超过 1,024 字节字段"
        "外置后热行长度、总落盘字节与账本增速。结构化事实：%s"
        % (index + 1, json.dumps(facts, ensure_ascii=False,
                                  separators=(",", ":"))))
    basis = (
        "事实依据：大正文命令输出摘录第 %d 次：%s；同时包含可核对的结构化"
        "事实 JSON 与日志摘录，用于覆盖字段阈值与行级阈值两条外置路径。"
        % (index + 1, log_text))
    return description, basis


def _run_evidence_phase(copy_root, gov_dir, today, repetitions, timeout,
                        operations, failures, label, payload_builder):
    current = _snapshot(gov_dir)
    log_bytes_start = _evidence_log_bytes(gov_dir)
    rows_before = _evidence_rows(gov_dir)
    added_rows = []
    for index in range(repetitions):
        description, basis = payload_builder(index, today)
        argv = [
            "evidence-append", "--task", "FEAT-143", "--type", "验证",
            "--description", description, "--basis", basis,
            "--artifacts", "docs/reviews/review-FEAT-086-DESIGN-R0.md",
            "--gate", "G11", "--conclusion", "✅ 完成", "--date", today]
        run = _run_client(copy_root, argv, timeout=timeout)
        after = _snapshot(gov_dir)
        rows_after = _evidence_rows(gov_dir)
        new_rows = _added_evd_rows(rows_before, rows_after)
        rows_before = rows_after
        row_bytes = [len(row.encode("utf-8")) for row in new_rows]
        added_rows.extend(row_bytes)
        record = _measure(
            current, after, "evidence-append", index + 1, run,
            extra={
                "sample_kind": label,
                "appended_row_bytes": row_bytes[0] if row_bytes else None,
                "new_rows": len(new_rows),
                "artifact_files": [
                    item["path"] for item in
                    write_amp.diff_snapshots(current, after)["files"]
                    if "/artifacts/" in item["path"]
                    and item["change"] == "added"],
            })
        operations.setdefault("evidence-append-%s" % label, []).append(record)
        if not record["success"]:
            failures.append({
                "op": "evidence-append-%s" % label, "index": index + 1,
                "client_error": run["client_error"],
                "stderr": run["stderr_head"]})
        current = after
    return current, {
        "rows": len(added_rows),
        "row_bytes": added_rows,
        "row_bytes_mean": (round(sum(added_rows) / len(added_rows), 1)
                           if added_rows else None),
        "row_bytes_max": max(added_rows) if added_rows else None,
        "ledger_delta_bytes": _evidence_log_bytes(gov_dir) - log_bytes_start,
    }


def _run_lock_phase(copy_root, gov_dir, repetitions, timeout,
                    operations, failures):
    current = _snapshot(gov_dir)
    ops_start = _ops_ledger_stats(gov_dir)
    lock_tasks = ["FEAT-%d" % (160 + index)
                  for index in range(repetitions)]
    for index, task_id in enumerate(lock_tasks):
        target = "docs/reviews/d11-probe-target-%d.md" % index
        argv = [
            "agent-locks-acquire", "--task", task_id, "--files", target,
            "--expected-new", target, "--role", "Developer",
            "--description", "D11 probe acquire %d" % (index + 1)]
        run = _run_client(copy_root, argv, timeout=timeout)
        after = _snapshot(gov_dir)
        record = _measure(current, after, "locks-acquire", index + 1, run)
        operations.setdefault("locks-acquire", []).append(record)
        if not record["success"]:
            failures.append({"op": "locks-acquire", "index": index + 1,
                             "client_error": run["client_error"],
                             "stderr": run["stderr_head"]})
        current = after
    for index, task_id in enumerate(lock_tasks):
        argv = [
            "locks-amend", "--task", task_id, "--reason",
            "D11 probe amend %d" % (index + 1), "--extend-by", "60"]
        run = _run_client(copy_root, argv, timeout=timeout)
        after = _snapshot(gov_dir)
        record = _measure(current, after, "locks-amend", index + 1, run)
        operations.setdefault("locks-amend", []).append(record)
        if not record["success"]:
            failures.append({"op": "locks-amend", "index": index + 1,
                             "client_error": run["client_error"],
                             "stderr": run["stderr_head"]})
        current = after
    for index, task_id in enumerate(lock_tasks):
        argv = ["locks-release", "--task", task_id]
        run = _run_client(copy_root, argv, timeout=timeout)
        after = _snapshot(gov_dir)
        record = _measure(current, after, "locks-release", index + 1, run)
        operations.setdefault("locks-release", []).append(record)
        if not record["success"]:
            failures.append({"op": "locks-release", "index": index + 1,
                             "client_error": run["client_error"],
                             "stderr": run["stderr_head"]})
        current = after
    ops_end = _ops_ledger_stats(gov_dir)
    return current, {
        "ops_start": ops_start,
        "ops_end": ops_end,
        "ops_added": ops_end["entries"] - ops_start["entries"],
        "lock_entries_added": (
            ops_end["lock_entries"] - ops_start["lock_entries"]),
    }


def _run_guard_phase(copy_root, gov_dir, repetitions, timeout, operations,
                     failures):
    current = _snapshot(gov_dir)
    ledger_start = _deferred_ledger_stats(gov_dir)
    # First run establishes the reconciliation baseline (amnesty).
    _run_client(copy_root, ["governance-write-guard"], timeout=timeout)
    first = _snapshot(gov_dir)
    for index in range(repetitions):
        run = _run_client(
            copy_root, ["governance-write-guard"], timeout=timeout)
        after = _snapshot(gov_dir)
        record = _measure(
            current, after, "task-priority-analysis", index + 1, run,
            extra={"sample_kind": "guard-zero-hit",
                   "deferred_ledger": _deferred_ledger_stats(gov_dir),
                   "run_index": index + 1})
        operations.setdefault("guard-zero-hit", []).append(record)
        if run["exit_code"] not in (0, 1):
            failures.append({"op": "guard-zero-hit", "index": index + 1,
                             "client_error": run["client_error"],
                             "stderr": run["stderr_head"]})
        current = after
    ledger_end = _deferred_ledger_stats(gov_dir)
    return current, {
        "ledger_start": ledger_start,
        "ledger_end": ledger_end,
        "zero_hit_observation_rows_added": (
            ledger_end["zero_hit_observation_rows"]
            - ledger_start["zero_hit_observation_rows"]),
        "observation_rows_added": (
            ledger_end["observation_rows"]
            - ledger_start["observation_rows"]),
        "rows_added": ledger_end["rows"] - ledger_start["rows"],
    }


def _summarize(operations):
    summary = {}
    for op_type, records in operations.items():
        successes = [item for item in records if item["success"]]
        if not successes:
            summary[op_type] = {"attempted": len(records), "succeeded": 0}
            continue
        entry = {
            "attempted": len(records),
            "succeeded": len(successes),
            "failed": len(records) - len(successes),
            "copies": sorted({item["copies"] for item in successes}),
            "net_new_bytes": {
                "min": min(item["net_new_bytes"] for item in successes),
                "max": max(item["net_new_bytes"] for item in successes),
                "mean": round(sum(item["net_new_bytes"] for item in successes)
                              / len(successes), 1),
            },
            "positive_bytes": {
                "min": min(item["positive_bytes"] for item in successes),
                "max": max(item["positive_bytes"] for item in successes),
                "mean": round(sum(item["positive_bytes"] for item in successes)
                              / len(successes), 1),
            },
            "main_record_bytes": {
                "min": min(item["main_record_bytes"] for item in successes),
                "max": max(item["main_record_bytes"] for item in successes),
                "mean": round(sum(item["main_record_bytes"]
                                  for item in successes) / len(successes), 1),
            },
        }
        summary[op_type] = entry
    return summary


def run_drill(project_root, repetitions=10, timeout=120, keep_copy=False):
    project_root = os.path.abspath(project_root)
    temp_root = tempfile.mkdtemp(prefix="spg-feat148-d11-probe-")
    copy_root = os.path.join(temp_root, "repo")
    try:
        build_info = build_working_copy(project_root, copy_root)
        gov_dir = os.path.join(copy_root, ".governance")
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        operations = {}
        failures = []
        minimal_before_log = _evidence_log_bytes(gov_dir)
        current, minimal = _run_evidence_phase(
            copy_root, gov_dir, today, repetitions, timeout, operations,
            failures, "minimal", _minimal_payload)
        large_before_log = _evidence_log_bytes(gov_dir)
        current, large = _run_evidence_phase(
            copy_root, gov_dir, today, repetitions, timeout, operations,
            failures, "large", _large_payload)
        current, locks = _run_lock_phase(
            copy_root, gov_dir, repetitions, timeout, operations, failures)
        current, guard = _run_guard_phase(
            copy_root, gov_dir, repetitions, timeout, operations, failures)
        summary = _summarize(operations)
        result = common_record(SCRIPT_VERSION)
        result.update({
            "schema": DRILL_SCHEMA,
            "mode": "isolated_working_tree_drill",
            "project_root": project_root,
            "copy_build": build_info,
            "evidence": {
                "minimal": minimal,
                "large": large,
                "minimal_before_log_bytes": minimal_before_log,
                "large_before_log_bytes": large_before_log,
            },
            "locks": locks,
            "guard": guard,
            "operations": operations,
            "summary": summary,
            "failures": failures,
            "definitions": {
                "copies": (
                    "write_amp._compute_copies caliber: every changed or "
                    "newly added non-empty file counts as one independent "
                    "record copy; artifact bodies under materials/**/artifacts "
                    "are counted explicitly."),
                "e6_same_caliber": (
                    "evidence-log.md hot-ledger delta bytes for the same "
                    "payload set (minimal + large); baseline = pre-D11 "
                    "writer, after = D11 writer."),
            },
        })
        if not keep_copy:
            write_amp._remove_temp_tree(temp_root)
            result["cleanup"] = {"removed": not os.path.exists(temp_root)}
        else:
            result["cleanup"] = {"removed": False, "temp_root": temp_root}
        return result
    except Exception:
        if not keep_copy:
            write_amp._remove_temp_tree(temp_root)
        raise


def compare_to_baseline(after, baseline):
    """E5/E6 comparisons against a recorded baseline run on the same probe."""
    out = {}
    base_ev = (baseline.get("summary") or {}).get("evidence-append-minimal") or {}
    after_ev = (after.get("summary") or {}).get("evidence-append-minimal") or {}
    base_net = ((base_ev.get("net_new_bytes") or {}).get("mean"))
    after_net = ((after_ev.get("net_new_bytes") or {}).get("mean"))
    if base_net is not None and after_net is not None:
        out["minimal_total_bytes_ratio"] = round(after_net / base_net, 3)
        out["minimal_total_bytes_after_mean"] = after_net
        out["minimal_total_bytes_baseline_mean"] = base_net
    base_large = ((baseline.get("evidence") or {}).get("large") or {})
    after_large = ((after.get("evidence") or {}).get("large") or {})
    if base_large.get("ledger_delta_bytes") and after_large.get(
            "ledger_delta_bytes"):
        out["large_ledger_delta_ratio"] = round(
            after_large["ledger_delta_bytes"]
            / base_large["ledger_delta_bytes"], 3)
        out["large_ledger_delta_baseline"] = base_large["ledger_delta_bytes"]
        out["large_ledger_delta_after"] = after_large["ledger_delta_bytes"]
    base_min = (baseline.get("evidence") or {}).get("minimal") or {}
    after_min = (after.get("evidence") or {}).get("minimal") or {}
    if base_min.get("ledger_delta_bytes"):
        out["minimal_ledger_delta_ratio"] = round(
            after_min["ledger_delta_bytes"]
            / base_min["ledger_delta_bytes"], 3)
    base_combined = (base_min.get("ledger_delta_bytes", 0)
                     + base_large.get("ledger_delta_bytes", 0))
    after_combined = (after_min.get("ledger_delta_bytes", 0)
                      + after_large.get("ledger_delta_bytes", 0))
    if base_combined:
        out["combined_e6_ledger_delta_ratio"] = round(
            after_combined / base_combined, 3)
        out["combined_e6_baseline"] = base_combined
        out["combined_e6_after"] = after_combined
    base_rows = list(base_min.get("row_bytes") or []) + list(
        base_large.get("row_bytes") or [])
    after_rows = list(after_min.get("row_bytes") or []) + list(
        after_large.get("row_bytes") or [])
    if base_rows and after_rows:
        out["combined_evd_row_mean_baseline"] = round(
            sum(base_rows) / len(base_rows), 1)
        out["combined_evd_row_mean_after"] = round(
            sum(after_rows) / len(after_rows), 1)
        out["combined_evd_row_max_after"] = max(after_rows)
    base_large_summary = ((baseline.get("summary") or {}).get(
        "evidence-append-large") or {})
    after_large_summary = ((after.get("summary") or {}).get(
        "evidence-append-large") or {})
    if base_large_summary.get("net_new_bytes") and after_large_summary.get(
            "net_new_bytes"):
        b = base_large_summary["net_new_bytes"]["mean"]
        a = after_large_summary["net_new_bytes"]["mean"]
        if b:
            out["large_total_disk_bytes_ratio"] = round(a / b, 3)
            out["large_total_disk_bytes_baseline_mean"] = b
            out["large_total_disk_bytes_after_mean"] = a
            out["large_copies_baseline"] = base_large_summary.get("copies")
            out["large_copies_after"] = after_large_summary.get("copies")
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repetitions", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--baseline", default="")
    parser.add_argument("--keep-copy", action="store_true")
    args = parser.parse_args(argv)
    result = run_drill(args.project_root, repetitions=args.repetitions,
                       timeout=args.timeout, keep_copy=args.keep_copy)
    if args.baseline:
        try:
            baseline = read_json(args.baseline)
        except (OSError, ValueError) as exc:
            baseline = {}
            result["baseline_error"] = str(exc)
        result["comparison_to_baseline"] = compare_to_baseline(
            result, baseline)
    write_json(args.out, result)
    print(json.dumps({
        "out": args.out,
        "evidence": result["evidence"],
        "locks": result["locks"],
        "guard": result["guard"],
        "comparison": result.get("comparison_to_baseline"),
        "failures": result["failures"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
