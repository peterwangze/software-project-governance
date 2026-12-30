# -*- coding: utf-8 -*-
"""T1 SQLite capability probe (architecture v1 §9 T1 / G4; D12 CI adaptation).

Stdlib only; the temporary database is created in the system temp dir and cleaned up.

Output JSON one line:
  python / sqlite_version / fts5 table creation / compile_options (FTS|JSON|THREADSAFE) /
  trigram three- and two-character CJK query hits / WAL effective / busy_timeout readback

Optional CLI assertions (used by the D12 Ubuntu self-built SQLite job so a
silently ignored LD_PRELOAD that falls back to the system SQLite cannot pass):
  --expect-sqlite-version 3.51.3
  --min-sqlite-version 3.51.3
  --expect-fts5 on|off
The observed JSON is still printed and written to --output before assertions
are reported, so failed runs retain their evidence in the CI artifact.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

FOUR_CH = "更正记录已归档"      # 待入库中文样本
Q3 = "更正记"                    # 三字查询（trigram 应命中）
Q2 = "更正"                      # 两字查询（trigram 预期不命中，交字面回退）


def probe():
    out = {}
    out["python"] = sys.version.replace("\n", " ")
    out["python_version"] = sys.version.split()[0]
    out["sqlite_version"] = sqlite3.sqlite_version
    out["python_sqlite3_module"] = sqlite3.version if hasattr(sqlite3, "version") else ""
    tmpd = tempfile.mkdtemp(prefix="spg-t1-probe-")
    db_path = os.path.join(tmpd, "probe.db")
    try:
        con = sqlite3.connect(db_path)
        cur = con.cursor()
        opts = [r[0] for r in cur.execute("PRAGMA compile_options").fetchall()]
        out["compile_options"] = [o for o in opts if any(k in o for k in ("FTS", "JSON", "THREADSAFE"))]
        out["fts4_enabled"] = any("FTS4" in o for o in opts)
        try:
            cur.execute("CREATE VIRTUAL TABLE t_fts5 USING fts5(x)")
            con.commit()
            out["fts5_create_table"] = True
        except Exception as e:  # noqa: BLE001
            out["fts5_create_table"] = False
            out["fts5_error"] = repr(e)
        if out["fts5_create_table"]:
            try:
                cur.execute("CREATE VIRTUAL TABLE t_tri USING fts5(x, tokenize='trigram')")
                cur.execute("INSERT INTO t_tri(x) VALUES (?)", (FOUR_CH,))
                con.commit()
                r3 = cur.execute("SELECT count(*) FROM t_tri WHERE t_tri MATCH ?", (Q3,)).fetchone()[0]
                r2 = cur.execute("SELECT count(*) FROM t_tri WHERE t_tri MATCH ?", (Q2,)).fetchone()[0]
                out["trigram_available"] = True
                out["trigram_q3_hits"] = r3          # 期望 1
                out["trigram_q2_hits"] = r2          # trigram 预期 0（两字 < 3 元）
                out["trigram_q3_query"] = Q3
                out["trigram_q2_query"] = Q2
            except Exception as e:  # noqa: BLE001
                out["trigram_available"] = False
                out["trigram_error"] = repr(e)
            # unicode61 对连续 CJK 的分词行为（佐证字面回退必要性）
            cur.execute("CREATE VIRTUAL TABLE t_u61 USING fts5(x)")
            cur.execute("INSERT INTO t_u61(x) VALUES (?)", (FOUR_CH,))
            con.commit()
            out["unicode61_q2_hits"] = cur.execute(
                "SELECT count(*) FROM t_u61 WHERE t_u61 MATCH ?", (Q2,)).fetchone()[0]
        # WAL capability readout (temporary probe database only; regular CI jobs keep rollback journal mode)
        out["journal_mode_wal"] = cur.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        # busy_timeout
        cur.execute("PRAGMA busy_timeout=5000")
        out["busy_timeout_readback"] = cur.execute("PRAGMA busy_timeout").fetchone()[0]
        con.close()
        # 重开库确认 WAL 持久生效
        con2 = sqlite3.connect(db_path)
        out["journal_mode_after_reopen"] = con2.execute("PRAGMA journal_mode").fetchone()[0]
        con2.close()
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)
    return out


def _version_tuple(value):
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def evaluate_probe_expectations(result, *, expect_sqlite_version=None,
                                min_sqlite_version=None, expect_fts5=None):
    """Return human-readable assertion failures; an empty list means all expectations hold."""
    failures = []
    actual_version = result.get("sqlite_version")
    if expect_sqlite_version is not None and actual_version != expect_sqlite_version:
        failures.append(
            "sqlite_version=%r, expected %r" % (actual_version, expect_sqlite_version))
    if min_sqlite_version is not None:
        actual_tuple = _version_tuple(actual_version)
        minimum_tuple = _version_tuple(min_sqlite_version)
        if actual_tuple is None or minimum_tuple is None or actual_tuple < minimum_tuple:
            failures.append(
                "sqlite_version=%r, expected >= %r" % (actual_version, min_sqlite_version))
    if expect_fts5 is not None:
        want_fts5 = expect_fts5 is True or expect_fts5 == "on"
        options = result.get("compile_options") or []
        has_flag = "ENABLE_FTS5" in options
        if has_flag != want_fts5:
            failures.append(
                "compile_options ENABLE_FTS5=%r, expected %s"
                % (has_flag, "present" if want_fts5 else "absent"))
        create_ok = bool(result.get("fts5_create_table"))
        if create_ok != want_fts5:
            failures.append(
                "fts5_create_table=%r, expected %r" % (create_ok, want_fts5))
    return failures


def _write_output(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload + "\n")


def build_parser():
    parser = argparse.ArgumentParser(description="T1 SQLite capability probe")
    parser.add_argument("--output", help="also write the JSON result to this path")
    parser.add_argument("--expect-sqlite-version",
                        help="assert sqlite_version equals this exact value")
    parser.add_argument("--min-sqlite-version",
                        help="assert sqlite_version is at least this version")
    parser.add_argument("--expect-fts5", choices=("on", "off"),
                        help="assert ENABLE_FTS5 compile flag and fts5 table support on/off")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    result = probe()
    payload = json.dumps(result, ensure_ascii=False)
    if args.output:
        _write_output(args.output, payload)
    print(payload)
    failures = evaluate_probe_expectations(
        result,
        expect_sqlite_version=args.expect_sqlite_version,
        min_sqlite_version=args.min_sqlite_version,
        expect_fts5=args.expect_fts5,
    )
    if failures:
        for failure in failures:
            print("T1 probe assertion failed: %s" % failure, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
