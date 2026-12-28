#!/usr/bin/env python3
"""FIX-689 thin command entry for the commit hook's migration-guide check.

The hook (``hooks/commit-msg`` Step 13) invokes this helper in a subprocess
with the task id, the evidence ledger and the two lookup roots.  The helper
selects the task's LATEST evidence row carrying a non-empty ``用户影响:``
passage (the same rule Check 17 uses) and judges only rules 5/6:

    STATUS  ALLOW | BLOCK
    CODE    REASON_OK | PATH_OK | REASON_BARE | REASON_WEAK | PATH_MISSING |
            NO_CARRIER | NOT_BREAKING
    EVD     the selected carrier id (empty when none)
    MESSAGE the business message (empty on allow, tab/newline-free)

Correction rows never compete for the latest carrier, but each one is
judged intrinsically too (v3 §2.1/§2.2/§2.4/§6): a bad correction row
blocks even when the carrier is good.

Exit codes: 0 allow, 1 business block, 2 tool failure (missing/read error,
import failure, unexpected exception).  Import failures happen INSIDE
``_run`` so ``main`` converts them to 2 (R0 P1-1): a broken installation
must reach the hook as UNAVAILABLE, never as a business block.  The hook
ignores this helper's stderr for parsing and passes it through unchanged.
"""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _load_dependencies():
    """Import the shared modules on first use (R0 P1-1).

    These imports are deliberately not module-level: an ImportError here is
    a tool failure (``main`` -> 2 -> UNAVAILABLE + allow in the hook), not a
    business block.  A module-level traceback would exit 1, which the hook
    (v4 §1.1) must treat as a block.
    """
    from governance_archive_data import expand_task_ids
    from plan_impact import evaluate_migration_guide, scan_user_impact_rows
    from plan_task_selection import _split_governance_table_row
    return (expand_task_ids, evaluate_migration_guide, scan_user_impact_rows,
            _split_governance_table_row)


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="FIX-689 migration-guide check (hook helper)")
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--search-root", action="append", default=[])
    parser.add_argument("--format", choices=("tsv",), default="tsv")
    return parser.parse_args(argv)


def _sanitize(text):
    return re.sub(r"[\t\r\n]+", " ", text or "").strip()


def _path_exists(value, search_roots):
    # Keep the hook's historical ``$root/$value`` string semantics (a value
    # starting with "/" is still checked under the root) and also check the
    # raw value relative to the current directory (v3 §3.3).
    for root in search_roots:
        if root and os.path.isfile(root + "/" + value):
            return True
    return os.path.isfile(value)


def _missing_message(value, search_roots):
    roots = ", ".join(search_roots + [os.getcwd()])
    return ("迁移指南路径不存在（已查仓库根、独立工作目录、当前目录）: "
            f"{value}。已查目录: {roots}。也可改写为 不需要（理由）")


def _correction_message(message, evd_id):
    return f"{message}（更正行 {evd_id}）"


def _emit(status, code, evd, message):
    print("STATUS\t" + _sanitize(status))
    print("CODE\t" + _sanitize(code))
    print("EVD\t" + _sanitize(evd))
    print("MESSAGE\t" + _sanitize(message))


def _run(argv):
    args = _parse_args(argv)
    (expand_task_ids, evaluate_migration_guide, scan_user_impact_rows,
     split_row) = _load_dependencies()
    evidence = os.path.abspath(args.evidence)
    if not os.path.isfile(evidence):
        print("USER IMPACT CHECK ERROR: evidence file not found: "
              + evidence, file=sys.stderr)
        return 2

    def path_exists(value):
        return _path_exists(value, args.search_root)

    def missing_context(value):
        return _missing_message(value, args.search_root)

    carriers, correction_rows = scan_user_impact_rows(
        evidence, task_ids={args.task}, split_row=split_row,
        expand_task_ids=expand_task_ids)
    carrier = carriers.get(args.task)
    carrier_decision = None
    if carrier is not None:
        carrier_decision = evaluate_migration_guide(
            carrier["description"], path_exists=path_exists,
            missing_context=missing_context)
        if carrier_decision["status"] == "BLOCKING":
            _emit("BLOCK", carrier_decision["code"], carrier["evd_id"],
                  carrier_decision["message"])
            return 1
    # Correction rows never compete for (or rescue) the carrier, but each one
    # is judged intrinsically for both the carrier and the no-carrier case
    # (v3 §2.1/§2.2/§2.4/§6).  One loop, and a distinct row_decision name so
    # the carrier's ALLOW code can never be shadowed (R2 P2-A / P3-F).
    for row in correction_rows:
        row_decision = evaluate_migration_guide(
            row["description"], path_exists=path_exists,
            missing_context=missing_context)
        if row_decision["status"] == "BLOCKING":
            _emit("BLOCK", row_decision["code"], row["evd_id"],
                  _correction_message(row_decision["message"], row["evd_id"]))
            return 1
    if carrier_decision is None:
        _emit("ALLOW", "NO_CARRIER", "", "no user-impact row for this task")
        return 0
    _emit("ALLOW", carrier_decision["code"] or "REASON_OK",
          carrier["evd_id"], "")
    return 0


def main(argv=None):
    try:
        return _run(sys.argv[1:] if argv is None else argv)
    except SystemExit as exc:
        # argparse --help exits 0; any other exit (usage error, or a
        # dependency calling sys.exit at import time) is a tool failure, so
        # it can never become a business block (R2 P3-C).
        return 0 if exc.code == 0 else 2
    except Exception as exc:  # tool failure, never a business block
        print("USER IMPACT CHECK ERROR: %s: %s"
              % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
