"""D11b receipt sealing helper (FEAT-148 / 0.105.0).

The unified sealing trigger: complete operation receipts
(``governance-store-ops.json`` entries) of a task are rolled into a cold
file under ``.governance/archive/receipts/`` in the SAME archive action that
archives the task.  The hot file keeps only the remaining (not-yet-archived)
operations; the cold file stores the full receipt objects unchanged so the
``operation_id`` / ``input_fingerprint`` / completion credential fields stay
intact for D9 reconciliation and audit.

Write order: cold file first (temp + os.replace), then the hot ledger is
rewritten without the sealed entries.  A crash between the two leaves the
receipt in both places; a retry is idempotent (identical cold entries are
reused, then the hot entries are removed).

Locking (B5): the hot ledger is read-mutated-written under the SAME
``governance_store.TargetLock`` that protects ``_ledger_transaction``, so a
concurrent evidence/lock operation cannot be lost to a stale seal snapshot.

Stdlib only, Python 3.9 compatible; the governance_store lock helpers are
imported lazily so module import remains light.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

LEDGER_FILE_NAME = "governance-store-ops.json"
COLD_DIR_REL = "archive/receipts"
COLD_SCHEMA = "ops-receipts-cold/1"


def _atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(tmp, path)


def cold_receipts_path(governance_dir, task_id):
    return Path(governance_dir) / COLD_DIR_REL / (
        "receipts-%s.json" % task_id)


def _cold_receipt_files(governance_dir):
    directory = Path(governance_dir) / COLD_DIR_REL
    if not directory.is_dir():
        return []
    return sorted(directory.glob("receipts-*.json"))


def _read_cold_doc(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("cold receipts unreadable (%s): %s" % (path, exc))
    operations = doc.get("operations") if isinstance(doc, dict) else None
    if not isinstance(operations, dict):
        raise ValueError("cold receipts file has no operations object: %s"
                         % path)
    return doc


def _seal_one_locked(governance_dir, ledger, task_id, now, dry_run):
    """Mutate *ledger* for one task; caller holds the ledger TargetLock."""
    governance_dir = Path(governance_dir)
    result = {"sealed": 0, "cold_path": None, "remaining": 0,
              "dry_run": bool(dry_run), "task_id": task_id}
    operations = ledger.get("operations")
    if not isinstance(operations, dict):
        raise ValueError("ops ledger has no operations object")
    matching = sorted(
        op_id for op_id, entry in operations.items()
        if isinstance(entry, dict) and entry.get("task_id") == task_id)
    result["remaining"] = len(operations) - len(matching)
    if not matching:
        return result, False
    cold_path = cold_receipts_path(governance_dir, task_id)
    cold_rel = cold_path.relative_to(governance_dir).as_posix()
    result["cold_path"] = cold_rel
    if dry_run:
        result["sealed"] = len(matching)
        return result, False
    cold = {}
    if cold_path.is_file():
        try:
            cold = json.loads(cold_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("cold receipts unreadable: %s" % exc)
    cold_ops = (cold.get("operations") if isinstance(cold, dict) else None)
    if not isinstance(cold_ops, dict):
        cold_ops = {}
    for op_id in matching:
        entry = operations[op_id]
        if op_id in cold_ops and cold_ops[op_id] != entry:
            raise ValueError(
                "cold receipt conflict for %s (%s)" % (op_id, task_id))
        cold_ops[op_id] = entry
    timestamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    cold_doc = {
        "schema": COLD_SCHEMA,
        "task_id": task_id,
        "sealed_at": timestamp,
        "operations": cold_ops,
    }
    _atomic_write_json(cold_path, cold_doc)
    for op_id in matching:
        operations.pop(op_id, None)
    result["sealed"] = len(matching)
    result["cold_operations"] = len(cold_ops)
    return result, True


def _load_hot_ledger_for_seal(governance_dir, op_id_for_error=None):
    """Load the hot ledger through governance_store's validated reader."""
    import governance_store as _gs
    try:
        return _gs._load_ledger(Path(governance_dir))
    except Exception as exc:  # StoreError / malformed ledger — keep ValueError
        raise ValueError("ops ledger unreadable: %s" % exc)


def _write_hot_ledger(governance_dir, ledger):
    import governance_store as _gs
    target = _gs._ledger_path(Path(governance_dir))
    data = (json.dumps(ledger, ensure_ascii=False, indent=2)
            + "\n").encode("utf-8")
    _gs._atomic_write_bytes(target, data)


def seal_task_receipts(governance_dir, task_id, *, now=None, dry_run=False,
                       timeout_seconds=10.0):
    """Roll *task_id*'s operation receipts from the hot ledger to a cold file.

    Returns ``{"sealed": n, "cold_path": rel-or-None, "remaining": m,
    "dry_run": bool}``.  Raises ``ValueError`` on a malformed ledger or a
    conflicting cold entry (caller decides loud disclosure vs abort).
    """
    governance_dir = Path(governance_dir)
    import governance_store as _gs
    lock_target = _gs._ledger_path(governance_dir)
    # A missing hot ledger is a no-op (matching the pre-lock behavior).
    if not lock_target.is_file() and not (governance_dir / LEDGER_FILE_NAME).is_file():
        return {"sealed": 0, "cold_path": None, "remaining": 0,
                "dry_run": bool(dry_run), "task_id": task_id}
    with _gs.TargetLock(lock_target, timeout_seconds):
        ledger = _load_hot_ledger_for_seal(governance_dir)
        result, changed = _seal_one_locked(
            governance_dir, ledger, task_id, now, dry_run)
        if changed and not dry_run:
            _write_hot_ledger(governance_dir, ledger)
        return result


def seal_archived_task_receipts(governance_dir, task_ids, *, now=None,
                                dry_run=False, timeout_seconds=10.0):
    """Seal receipts for each archived task id (one lock, aggregated summary)."""
    governance_dir = Path(governance_dir)
    summary = {"sealed": 0, "dry_run": bool(dry_run), "tasks": {}}
    task_ids = sorted(set(task_ids or ()))
    if not task_ids:
        return summary
    import governance_store as _gs
    lock_target = _gs._ledger_path(governance_dir)
    if not lock_target.is_file() and not (governance_dir / LEDGER_FILE_NAME).is_file():
        for task_id in task_ids:
            summary["tasks"][task_id] = {
                "sealed": 0, "cold_path": None, "remaining": 0,
                "dry_run": bool(dry_run), "task_id": task_id}
        return summary
    any_changed = False
    with _gs.TargetLock(lock_target, timeout_seconds):
        ledger = _load_hot_ledger_for_seal(governance_dir)
        for task_id in task_ids:
            item, changed = _seal_one_locked(
                governance_dir, ledger, task_id, now, dry_run)
            summary["tasks"][task_id] = item
            summary["sealed"] += item.get("sealed", 0)
            any_changed = any_changed or changed
        if any_changed and not dry_run:
            _write_hot_ledger(governance_dir, ledger)
    return summary


def lookup_cold_receipt(governance_dir, task_id, operation_id):
    """Return the cold receipt object for ``(task_id, operation_id)`` or None."""
    cold_path = cold_receipts_path(governance_dir, task_id)
    if not cold_path.is_file():
        return None
    try:
        doc = json.loads(cold_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    operations = doc.get("operations") if isinstance(doc, dict) else None
    if not isinstance(operations, dict):
        return None
    entry = operations.get(operation_id)
    return entry if isinstance(entry, dict) else None


def lookup_cold_receipt_any(governance_dir, operation_id):
    """Find *operation_id* across all cold receipt files (task unknown)."""
    for path in _cold_receipt_files(governance_dir):
        try:
            doc = _read_cold_doc(path)
        except ValueError:
            continue
        entry = doc["operations"].get(operation_id)
        if isinstance(entry, dict):
            return entry
    return None


def all_cold_operations(governance_dir):
    """Merged operations map from every cold receipts file (fail-closed).

    Raises ``ValueError`` when a cold file is unreadable/malformed: consumers
    must not silently ignore a damaged completion-credential store.
    """
    merged = {}
    for path in _cold_receipt_files(governance_dir):
        doc = _read_cold_doc(path)
        for op_id, entry in doc["operations"].items():
            if not isinstance(entry, dict):
                raise ValueError(
                    "cold receipt entry %r in %s is not an object"
                    % (op_id, path))
            merged.setdefault(op_id, entry)
    return merged


def lookup_operation_receipt(governance_dir, operation_id):
    """Look up one operation receipt in hot then cold (task unknown)."""
    if not operation_id:
        return None
    hot_path = Path(governance_dir) / LEDGER_FILE_NAME
    hot_entry = None
    if hot_path.is_file():
        try:
            data = json.loads(hot_path.read_text(encoding="utf-8"))
            ops = data.get("operations") if isinstance(data, dict) else None
            if isinstance(ops, dict) and isinstance(ops.get(operation_id), dict):
                hot_entry = ops[operation_id]
        except (OSError, ValueError):
            hot_entry = None
    if hot_entry is not None:
        return hot_entry
    return lookup_cold_receipt_any(governance_dir, operation_id)
