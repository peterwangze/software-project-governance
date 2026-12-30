"""D1 real cross-process lock / T4 suite (discovered on Windows CI and Ubuntu).

Runs the real OS file lock (msvcrt on Windows / fcntl.flock on POSIX) and the
T4 scenarios in the default rollback-journal mode on non-whitelisted hosts;
on the self-built SQLite >= 3.51.3 Linux job the whitelist puts these same
builds in WAL mode, and ``test_explicit_wal_test_entry_respects_fix_line``
asserts ``PRAGMA journal_mode == 'wal'`` through the test-only explicit entry.

All fixtures are temp trees; workers are real subprocesses via d1_worker.py.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for entry in (str(_HERE), str(_INFRA_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import governance_index as gi  # noqa: E402
import index_corpus as ic  # noqa: E402
import index_lock as il  # noqa: E402

WORKER = str(_HERE / "d1_worker.py")
PYTHON = sys.executable


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _make_governance(root):
    gov = os.path.join(root, ".governance")
    _write(os.path.join(gov, "plan-tracker.md"), (
        "# 项目管理工作流插件\n\n"
        "| 优先级 | ID | 事项 | 状态 |\n| --- | --- | --- | --- |\n"
        "| P1 | FEAT-001 | 并发场景任务 | 进行中 |\n"
    ))
    _write(os.path.join(gov, "evidence-log.md"), (
        "# 当前项目证据记录\n\n"
        "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| EVD-001 | FEAT-001 | 阶段 | 类型 | 治理索引并发测试正文 | loc | dev | 2026-12-30 | G5 | refs[governance_id:DEC-001=resolvable] |\n"
    ))
    _write(os.path.join(gov, "decision-log.md"), (
        "# 当前项目决策记录\n\n"
        "| 编号 | 日期 | 主题 | 决策人 | 关联任务 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| DEC-001 | 2026-12-30 | 并发测试决策主题 | Coordinator | FEAT-001 |\n"
    ))
    _write(os.path.join(gov, "risk-log.md"), (
        "# 当前项目风险记录\n\n"
        "| 编号 | 日期 | 风险/阻塞描述 | 严重级别 | 关联任务 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| RISK-001 | 2026-12-30 | 并发测试风险描述 | 低 | FEAT-001 |\n"
    ))
    return gov


def _spawn(args):
    return subprocess.Popen(
        [PYTHON, "-I", WORKER] + [str(arg) for arg in args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace")


def _wait_line(proc, timeout=15.0):
    deadline = time.monotonic() + timeout
    line = proc.stdout.readline()
    if not line and time.monotonic() < deadline:
        # give it one short chance if normally buffered
        time.sleep(0.05)
        line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read() if proc.poll() is not None else ""
        raise AssertionError("worker did not produce expected line; stderr=%s"
                             % err[-1000:])
    return line.strip()


def _run_worker(args, timeout=30):
    proc = _spawn(args)
    out, err = proc.communicate(timeout=timeout)
    return proc.returncode, out.strip(), err.strip()


def _parse_last_json(stdout):
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError("no JSON line in worker output: %r" % stdout)


def _build_checked(test, gov, idx, budget_ms=30000):
    result = gi.build_index(gov, idx, budget_ms=budget_ms)
    test.assertTrue(result.get("ok"), result)
    expected = "wal" if il.wal_whitelisted() else "delete"
    test.assertEqual(result["journal_mode"], expected)
    return result


def _quick_check(idx):
    conn = sqlite3.connect(idx)
    try:
        return [row[0] for row in conn.execute("PRAGMA quick_check")]
    finally:
        conn.close()


def explicit_wal_build(governance_root, index_path):
    """Test-only explicit WAL entry. Never available at runtime.

    Refuses outside the >= 3.51.3 Linux fix line (must not be used to bypass
    the whitelist on older SQLite or Windows); on the qualifying build it
    forces the WAL decision and returns the normal build result.
    """
    version = il.parse_version(sqlite3.sqlite_version)
    if not (sys.platform.lower().startswith("linux")
            and version >= (3, 51, 3)):
        raise RuntimeError(
            "explicit WAL test entry refused: SQLite %s on %s is below the "
            "3.51.3 Linux fix line" % (sqlite3.sqlite_version, sys.platform))
    original = gi._wal_allowed
    gi._wal_allowed = lambda: True
    try:
        return gi.build_index(governance_root, index_path, budget_ms=30000)
    finally:
        gi._wal_allowed = original


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-lock-")
        self.root = self.temp.name

    def tearDown(self):
        self.temp.cleanup()

    def test_real_lock_serializes_and_times_out(self):
        lockfile = os.path.join(self.root, ".index.lock")
        holder = _spawn(["hold-lock", lockfile, "0.8"])
        try:
            self.assertEqual(_wait_line(holder), "LOCKED")
            started = time.monotonic()
            code, out, err = _run_worker(["try-lock", lockfile, "0.15"])
            elapsed = time.monotonic() - started
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(result["result"], "timeout", out)
            self.assertGreaterEqual(elapsed, 0.1)
            self.assertLess(elapsed, 1.5)
        finally:
            holder.communicate(timeout=10)
        self.assertTrue(os.path.isfile(lockfile))
        code, out, err = _run_worker(["try-lock", lockfile, "2.0"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["result"], "acquired")
        self.assertTrue(os.path.isfile(lockfile), "lock file is reused")

    def test_build_waits_or_reports_busy_behind_real_lock(self):
        gov = _make_governance(self.root)
        idx = os.path.join(self.root, "index.sqlite")
        lockfile = il.lock_path(gov)
        holder = _spawn(["hold-lock", lockfile, "1.0"])
        try:
            self.assertEqual(_wait_line(holder), "LOCKED")
            busy = gi.build_index(gov, idx, budget_ms=150)
            self.assertFalse(busy.get("ok"))
            self.assertEqual(busy["status"], "busy")
            self.assertEqual(busy["reason"], "lock_timeout")
            self.assertFalse(os.path.isfile(idx))
        finally:
            holder.communicate(timeout=10)
        built = _build_checked(self, gov, idx)
        self.assertEqual(built["status"], "built")


class T4ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-t4-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        # Workers use the default index path so every process shares it.
        self.idx = os.path.join(self.gov, ".index.sqlite")
        self.readings = {}

    def tearDown(self):
        self.temp.cleanup()

    def test_concurrent_refresh_with_real_lock_and_readers(self):
        _build_checked(self, self.gov, self.idx)
        for processes in (2, 4):
            scenario = "procs_%d" % processes
            iterations = 6
            refresh_procs = [
                _spawn(["refresh-loop", self.gov, "W%d" % i,
                        iterations, "12000"])
                for i in range(processes)]
            query_procs = [
                _spawn(["query-loop", self.gov, "60", "0.01", "2000",
                        "治理索引"])
                for _ in range(2)]
            started = time.perf_counter()
            refresh_outputs = []
            for proc in refresh_procs:
                out, err = proc.communicate(timeout=90)
                self.assertEqual(proc.returncode, 0,
                                 "refresh worker failed: %s %s" % (out, err))
                refresh_outputs.append(_parse_last_json(out))
            query_outputs = []
            for proc in query_procs:
                out, err = proc.communicate(timeout=90)
                self.assertEqual(proc.returncode, 0,
                                 "query worker failed: %s %s" % (out, err))
                query_outputs.append(_parse_last_json(out))
            wall = time.perf_counter() - started
            for item in refresh_outputs:
                self.assertEqual(item["ok"], item["iterations"], item)
                self.assertEqual(item["errors"], [], item)
            for item in query_outputs:
                self.assertGreater(item["iterations"], 0)
                self.assertGreaterEqual(item["fallback_rate"], 0.0)
                self.assertLessEqual(item["fallback_rate"], 1.0)
                self.assertEqual(item.get("invalid_hits"), 0, item)
                for rid in item.get("hit_ids", []):
                    self.assertRegex(
                        rid, r"^(EVD-001|FEAT-001|EVD-WW?\d+-\d+)$")
            self.assertEqual(_quick_check(self.idx), ["ok"])
            conn = sqlite3.connect(self.idx)
            try:
                rows_with_id = conn.execute(
                    "SELECT COUNT(*) FROM records WHERE id LIKE 'EVD-W%'"
                ).fetchone()[0]
                total = conn.execute(
                    "SELECT COUNT(*) FROM records").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(rows_with_id, processes * iterations)
            self.assertGreater(total, rows_with_id)
            final_refresh = gi.refresh_index(self.gov, self.idx,
                                             budget_ms=20000)
            self.assertTrue(final_refresh.get("ok"), final_refresh)
            final_status = gi.status_index(self.gov, self.idx)
            self.assertEqual(final_status["status"], "fresh")
            query = gi.query_index(
                self.gov, "治理索引", self.idx, limit=500)
            self.assertEqual(query["status"], "fresh")
            self.assertGreater(query["count"], 0)
            expected_mode = "fts" if gi.probe_fts5() else "fallback"
            self.assertEqual(query["mode"], expected_mode, query)
            if expected_mode == "fallback":
                self.assertEqual(query["fallback_reason"], "no_fts5", query)
            qids = [hit["id"] for hit in query["hits"]]
            for worker in range(processes):
                for index in range(iterations):
                    self.assertIn("EVD-WW%d-%d" % (worker, index), qids)
            gov_abs = os.path.abspath(self.gov)
            for hit in query["hits"]:
                full = os.path.join(gov_abs, *hit["path"].split("/"))
                with open(full, encoding="utf-8",
                          errors="replace") as handle:
                    lines = ic.normalize_newlines(handle.read()).split("\n")
                line = lines[hit["line"] - 1]
                self.assertEqual(ic.sha256_text(line), hit["row_sha256"])
                self.assertLessEqual(len(hit["brief"]), 60)
            self.saved_readings = self.readings
            self.readings[scenario] = {
                "processes": processes,
                "txns_per_process": iterations,
                "wall_seconds": round(wall, 3),
                "refresh_errors": sum(len(item["errors"])
                                      for item in refresh_outputs),
                "query_fallback_rate_max": max(
                    item["fallback_rate"] for item in query_outputs),
                "query_elapsed_ms_mean": round(
                    sum(item["elapsed_ms_mean"] for item in query_outputs)
                    / len(query_outputs), 3),
                "query_elapsed_ms_max": max(
                    item["elapsed_ms_max"] for item in query_outputs),
                "journal_mode": "wal" if il.wal_whitelisted() else "delete",
            }
            # Fresh scenario directory per process count.
            self.gov = _make_governance(
                tempfile.mkdtemp(prefix="s%d-" % processes, dir=self.root))
            self.idx = os.path.join(self.gov, ".index.sqlite")
            _build_checked(self, self.gov, self.idx)


class T4CrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-crash-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")
        _build_checked(self, self.gov, self.idx)

    def tearDown(self):
        self.temp.cleanup()

    def test_killed_write_transaction_recovers_on_next_write_path(self):
        before = sqlite3.connect(self.idx)
        try:
            before_count = before.execute(
                "SELECT COUNT(*) FROM records").fetchone()[0]
        finally:
            before.close()
        worker = _spawn(["hold-txn", self.idx, "10"])
        self.assertEqual(_wait_line(worker), "TXN_OPEN")
        worker.kill()
        worker.communicate(timeout=10)
        # Read face may fall back while the hot journal is unrecovered.
        result = gi.refresh_index(self.gov, self.idx, budget_ms=20000)
        self.assertTrue(result.get("ok"), result)
        self.assertIn(result["status"], ("fresh", "refreshed"))
        conn = sqlite3.connect(self.idx)
        try:
            self.assertEqual(
                [row[0] for row in conn.execute("PRAGMA quick_check")],
                ["ok"])
            txn_rows = conn.execute(
                "SELECT COUNT(*) FROM index_meta WHERE key='d1_worker_txn'"
            ).fetchone()[0]
            count = conn.execute(
                "SELECT COUNT(*) FROM records").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(txn_rows, 0)
        self.assertEqual(count, before_count)
        status = gi.status_index(self.gov, self.idx)
        self.assertEqual(status["status"], "fresh")
        query = gi.query_index(self.gov, "治理索引", self.idx)
        self.assertEqual(query["status"], "fresh")
        self.assertGreater(query["count"], 0)

    def test_stale_build_temp_files_cleaned(self):
        stale = os.path.join(self.root, ".index.build-stale.sqlite")
        with open(stale, "wb") as handle:
            handle.write(b"partial temp")
        result = gi.build_index(self.gov, self.idx, budget_ms=30000)
        self.assertTrue(result.get("ok"), result)
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")


class T4CorruptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-corrupt-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")
        _build_checked(self, self.gov, self.idx)

    def tearDown(self):
        self.temp.cleanup()

    def test_corrupted_index_triggers_rebuild(self):
        size = os.path.getsize(self.idx)
        with open(self.idx, "r+b") as handle:
            handle.truncate(size // 2)
        status = gi.status_index(self.gov, self.idx)
        self.assertIn(status["status"], ("corrupt", "schema_mismatch"))
        query = gi.query_index(self.gov, "治理索引", self.idx)
        self.assertEqual(query["mode"], "source_fallback")
        self.assertGreater(query["count"], 0)
        started = time.perf_counter()
        result = gi.refresh_index(self.gov, self.idx, budget_ms=30000)
        elapsed = time.perf_counter() - started
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["status"], "rebuilt")
        self.assertIn(result["reason"], ("corrupt", "schema_mismatch"))
        self.assertLess(elapsed, 5.0)
        self.assertEqual(_quick_check(self.idx), ["ok"])
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")
        good = gi.query_index(self.gov, "治理索引", self.idx)
        self.assertEqual(good["status"], "fresh")
        self.assertGreater(good["count"], 0)
        self.saved_readings = {
            "rebuild_seconds": round(elapsed, 3),
            "reason": result["reason"],
            "journal_mode": result["journal_mode"],
        }


class T4OccupiedTargetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-occupied-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")
        _build_checked(self, self.gov, self.idx)

    def tearDown(self):
        self.temp.cleanup()

    def test_open_target_bounded_retry_and_marker_clear(self):
        holder = subprocess.Popen(
            [PYTHON, "-I", WORKER, "hold-open", self.idx, "1.5"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace")
        expect_pending = os.name == "nt" or il.wal_whitelisted()
        try:
            self.assertEqual(_wait_line(holder), "OPEN")
            started = time.monotonic()
            result = gi.build_index(self.gov, self.idx, budget_ms=600)
            elapsed = time.monotonic() - started
            if expect_pending:
                # Windows holds the target file open; POSIX WAL holds live
                # -shm/-wal sidecars.  Both must wait/retry within budget and
                # report pending_rebuild instead of unlinking active handles.
                self.assertFalse(result.get("ok"), result)
                self.assertEqual(result["status"], "pending_rebuild")
                self.assertEqual(result["reason"], "replace_failed")
                if os.name == "nt":
                    self.assertGreaterEqual(result["replace_attempts"], 2)
                self.assertGreater(elapsed, 0.2)
                self.assertLess(elapsed, 2.0)
                self.assertTrue(
                    os.path.isfile(il.pending_marker_path(self.gov)))
                status = gi.status_index(self.gov, self.idx)
                self.assertEqual(status["status"], "pending_rebuild")
                query = gi.query_index(self.gov, "治理索引",
                                       self.idx)
                self.assertEqual(query["status"], "pending_rebuild")
                self.assertEqual(query["mode"], "source_fallback")
                self.assertGreater(query["count"], 0)
            else:
                # POSIX rollback mode atomically replaces even when another
                # process has the old database open (no live sidecar).
                self.assertTrue(result.get("ok"), result)
        finally:
            holder.communicate(timeout=10)
        if expect_pending:
            rebuilt = gi.refresh_index(self.gov, self.idx, budget_ms=30000)
            self.assertTrue(rebuilt.get("ok"), rebuilt)
            self.assertEqual(rebuilt["reason"], "pending_rebuild")
            self.assertIsNone(il.read_pending_marker(self.gov))
            self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                             "fresh")


class WalExplicitEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-wal-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.root, "index.sqlite")

    def tearDown(self):
        self.temp.cleanup()

    def test_explicit_wal_test_entry_respects_fix_line(self):
        allowed = il.wal_whitelisted()
        if not allowed:
            with self.assertRaises(RuntimeError):
                explicit_wal_build(self.gov, self.idx)
            self.assertFalse(os.path.isfile(self.idx))
            normal = _build_checked(self, self.gov, self.idx)
            self.assertEqual(normal["journal_mode"], "delete")
            return
        result = explicit_wal_build(self.gov, self.idx)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["journal_mode"], "wal")
        conn = sqlite3.connect(self.idx)
        try:
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
            meta = gi._read_meta(conn)
            self.assertEqual(journal, "wal")
            self.assertEqual(meta["journal_mode"], "wal")
            self.assertEqual(meta["schema_version"], str(gi.SCHEMA_VERSION))
        finally:
            conn.close()
        query = gi.query_index(self.gov, "治理索引", self.idx)
        expected_mode = "fts" if gi.probe_fts5() else "fallback"
        self.assertEqual(query["mode"], expected_mode, query)
        if expected_mode == "fallback":
            self.assertEqual(query["fallback_reason"], "no_fts5", query)
        refresh = gi.refresh_index(self.gov, self.idx, budget_ms=30000)
        self.assertTrue(refresh.get("ok"), refresh)


@unittest.skipUnless(
    sys.platform.lower().startswith("linux") and il.wal_whitelisted(),
    "requires POSIX WAL whitelist (Linux SQLite >= 3.51.3)")
class WalConcurrentReaderRebuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="d1-walconc-")
        self.root = self.temp.name
        self.gov = _make_governance(self.root)
        self.idx = os.path.join(self.gov, ".index.sqlite")

    def tearDown(self):
        self.temp.cleanup()

    def test_wal_reader_sidecars_are_not_unlinked_during_rebuild(self):
        built = _build_checked(self, self.gov, self.idx, budget_ms=20000)
        self.assertEqual(built["journal_mode"], "wal")
        reader = _spawn(["wal-reader-hold", self.idx, "0.8"])
        query_proc = None
        try:
            self.assertEqual(_wait_line(reader), "READER_OPEN")
            query_proc = _spawn([
                "query-loop", self.gov, "45", "0.01", "2000", "治理索引"])
            # The reader holds a WAL read transaction (live -shm/-wal); the
            # rebuild must wait/retry instead of unlinking active sidecars.
            result = gi.build_index(self.gov, self.idx, budget_ms=15000)
            self.assertTrue(result.get("ok"), result)
            self.assertEqual(result["journal_mode"], "wal")
            out, err = reader.communicate(timeout=30)
            self.assertEqual(reader.returncode, 0, (out, err))
            reader_result = _parse_last_json(out)
            self.assertEqual(reader_result.get("errors"), [])
            self.assertGreater(reader_result.get("rows"), 0)
            self.assertGreater(reader_result.get("count"), 0)
            q_out, q_err = query_proc.communicate(timeout=30)
            self.assertEqual(query_proc.returncode, 0, (q_out, q_err))
            q_result = _parse_last_json(q_out)
            self.assertEqual(q_result.get("invalid_hits"), 0, q_result)
            self.assertGreater(q_result.get("iterations"), 0)
        finally:
            if reader.poll() is None:
                reader.kill()
                reader.communicate(timeout=10)
            if query_proc is not None and query_proc.poll() is None:
                query_proc.kill()
                query_proc.communicate(timeout=10)
        self.assertEqual(gi.status_index(self.gov, self.idx)["status"],
                         "fresh")
        query = gi.query_index(self.gov, "治理索引", self.idx)
        self.assertEqual(query["status"], "fresh", query)
        self.assertGreater(query["count"], 0)


if __name__ == "__main__":
    unittest.main()
