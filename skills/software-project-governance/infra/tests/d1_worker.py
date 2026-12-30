"""Subprocess worker for D1 index lock / T4 concurrency tests.

Run as ``python -I d1_worker.py <mode> ...``.  Modes:
  hold-lock <lockfile> <seconds>
  try-lock <lockfile> <timeout_seconds>
  hold-txn <index_db> <seconds>
  hold-open <index_db> <seconds>
  refresh-loop <governance_root> <worker_id> <iterations> <budget_ms>
  query-loop <governance_root> <iterations> <interval_s> <budget_ms> [query]
  wal-reader-hold <index_db> <seconds>
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_INFRA_DIR = os.path.dirname(_HERE)
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

import governance_index  # noqa: E402
import index_lock  # noqa: E402


def _mode_hold_lock(args):
    lockfile, seconds = args[0], float(args[1])
    with index_lock.cross_process_lock(lockfile, timeout_s=10.0):
        print("LOCKED", flush=True)
        time.sleep(seconds)
    return 0


def _mode_try_lock(args):
    lockfile, timeout = args[0], float(args[1])
    try:
        with index_lock.cross_process_lock(lockfile, timeout_s=timeout):
            print(json.dumps({"result": "acquired", "timeout": timeout}))
            return 0
    except index_lock.LockTimeoutError as exc:
        print(json.dumps({"result": "timeout", "timeout": timeout,
                          "error_detail": str(exc)}))
        return 0


def _mode_hold_txn(args):
    db_path, seconds = args[0], float(args[1])
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO index_meta(key, value) VALUES('d1_worker_txn', '1')")
        print("TXN_OPEN", flush=True)
        time.sleep(seconds)
        conn.commit()
    finally:
        conn.close()
    return 0


def _mode_hold_open(args):
    db_path, seconds = args[0], float(args[1])
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("SELECT COUNT(*) FROM records").fetchone()
        print("OPEN", flush=True)
        time.sleep(seconds)
    finally:
        conn.close()
    return 0


def _worker_ledger_path(governance_root, worker_id):
    return os.path.join(governance_root, "worker-%s.md" % worker_id)


def _mode_refresh_loop(args):
    gov, worker_id = args[0], args[1]
    iterations, budget_ms = int(args[2]), int(args[3])
    ledger = _worker_ledger_path(gov, worker_id)
    header = (
        "# worker %s\n\n"
        "| 编号 | 对应任务 ID | 证据说明 | 提交日期 |\n"
        "| --- | --- | --- | --- |\n" % worker_id
    )
    with open(ledger, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(header)
    ok_count = 0
    statuses = {}
    errors = []
    started = time.perf_counter()
    for index in range(iterations):
        row = (
            "| EVD-W%s-%d | FEAT-001 | 并发刷新行 %s %d 治理索引 | "
            "2026-12-30 |\n" % (worker_id, index, worker_id, index)
        )
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(row)
        result = governance_index.refresh_index(
            gov, budget_ms=budget_ms)
        status = result.get("status")
        statuses[status] = statuses.get(status, 0) + 1
        if result.get("ok"):
            ok_count += 1
        else:
            errors.append({"status": status, "reason": result.get("reason"),
                           "error_detail": result.get("error_detail")})
        time.sleep(0.01)
    elapsed = time.perf_counter() - started
    print(json.dumps({
        "worker": worker_id, "iterations": iterations, "ok": ok_count,
        "statuses": statuses, "errors": errors,
        "seconds": round(elapsed, 3),
    }, ensure_ascii=False))
    return 0 if not errors else 1


def _mode_query_loop(args):
    gov, iterations = args[0], int(args[1])
    interval = float(args[2])
    budget_ms = int(args[3])
    query = args[4] if len(args) > 4 else "治理索引"
    statuses = {}
    modes = {}
    fallbacks = 0
    elapsed_total = 0.0
    elapsed_max = 0.0
    hit_ids = set()
    invalid_hits = 0
    started = time.perf_counter()
    for index in range(iterations):
        result = governance_index.query_index(
            gov, query, limit=4, budget_ms=budget_ms)
        status = result.get("status")
        mode = result.get("mode")
        statuses[status] = statuses.get(status, 0) + 1
        modes[mode] = modes.get(mode, 0) + 1
        elapsed = float(result.get("elapsed_ms") or 0.0)
        elapsed_total += elapsed
        elapsed_max = max(elapsed_max, elapsed)
        if mode == "source_fallback":
            fallbacks += 1
        for hit in (result.get("hits") or []):
            rid = hit.get("id") if isinstance(hit, dict) else None
            brief = hit.get("brief") if isinstance(hit, dict) else None
            if (isinstance(hit, dict) and rid and hit.get("row_sha256")
                    and hit.get("path") and isinstance(brief, str)
                    and len(brief) <= 60):
                hit_ids.add(rid)
            else:
                invalid_hits += 1
        if interval > 0:
            time.sleep(interval)
    elapsed = time.perf_counter() - started
    print(json.dumps({
        "iterations": iterations, "statuses": statuses, "modes": modes,
        "fallbacks": fallbacks,
        "fallback_rate": round(fallbacks / iterations, 4),
        "elapsed_ms_mean": round(elapsed_total / iterations, 3),
        "elapsed_ms_max": round(elapsed_max, 3),
        "hit_ids": sorted(hit_ids),
        "invalid_hits": invalid_hits,
        "seconds": round(elapsed, 3),
    }, ensure_ascii=False))
    return 0


def _mode_wal_reader_hold(args):
    """Hold an open WAL read transaction so readers' sidecars stay live."""
    db_path, seconds = args[0], float(args[1])
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT id, row_sha256 FROM records WHERE kind != 'ref' "
            "ORDER BY rowid LIMIT 10").fetchall()
        print("READER_OPEN", flush=True)
        time.sleep(seconds)
        count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        print(json.dumps({
            "rows": len(rows), "count": count,
            "ids": [row[0] for row in rows if row[0]],
            "errors": [],
        }, ensure_ascii=False))
        return 0
    except sqlite3.Error as exc:
        print(json.dumps({
            "rows": 0, "count": 0, "ids": [],
            "errors": ["%s: %s" % (type(exc).__name__, exc)],
        }, ensure_ascii=False))
        return 1
    finally:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        conn.close()


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        print("usage: d1_worker.py <mode> args...", file=sys.stderr)
        return 2
    mode, rest = args[0], args[1:]
    handlers = {
        "hold-lock": _mode_hold_lock,
        "try-lock": _mode_try_lock,
        "hold-txn": _mode_hold_txn,
        "hold-open": _mode_hold_open,
        "refresh-loop": _mode_refresh_loop,
        "query-loop": _mode_query_loop,
        "wal-reader-hold": _mode_wal_reader_hold,
    }
    handler = handlers.get(mode)
    if handler is None:
        print("unknown mode: %s" % mode, file=sys.stderr)
        return 2
    return handler(rest)


if __name__ == "__main__":
    sys.exit(main())
