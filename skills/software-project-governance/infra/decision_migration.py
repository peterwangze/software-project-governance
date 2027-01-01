"""FEAT-061 — migration controller + projector (0.88.0 阶段 C1 · P1).

Layers 4/5 of the six-layer Repository boundary (see decision_repository
docstring for the full map):

    Layer 4  Projector            — the migration-time md regeneration
                                    with fencing (per-append projection
                                    attempts live in the write service;
                                    this module owns the regenerations
                                    that must survive crashes and late
                                    writers).
    Layer 5  Migration Controller — freeze / manifest gate / shadow /
                                    activate / rollback orchestration over
                                    the persisted authority state machine.

Requirement sources (consumed, never re-stated): DEC-237 (arch 复核 —
C1-ARCH-01…10), version-plan-0.88.0 §1/§2-C1 (独立性三规则 / 七步路径 /
冻结窗完整性双向摘要复核), FEAT-060 (three-phase recoverable transaction:
journal → apply → finalize, resume by judging the WORLD).

Scope fence (破坏性红线, honored by construction): this controller can
execute EVERYTHING in rehearsal sandboxes and test worlds, but the REAL
authority cutover is NOT part of this ticket — activation requires a
PASSing independent proof pack (the verifier subprocess, Layer 6) and a
Coordinator authorization recorded per arch 实施顺序第 6 步 (演练后才授权).
Nothing here writes `.governance/` records: all migration artifacts live
under ``.governance/.decision-migration/<migration_id>/`` (machine state,
same artifact class as ``governance-store-ops.json``), and every mutating
command takes an explicit ``--gov-dir`` (no default that could point at a
real host's records from a bare cwd).

C1-ARCH clause map (this module):

  * ARCH-01  persisted state machine drives every transition here via
             ``write_authority_transition`` (single linearization point =
             the atomic marker replace); activate/rollback/cancel all
             fence on epoch + owner token.
  * ARCH-02  freeze records the four closure conditions explicitly
             (writes-rejected / in-flight converged via the md target
             lock / ops classified via the ledger scan / input fixed via
             the manifest digest gate) — acquiring a lock or a timestamp
             alone is NEVER treated as "frozen".
  * ARCH-03  the origin manifest is produced by the INDEPENDENT read-only
             verifier sampler and retained; this controller only READS it
             and refuses on any mismatch — it never overwrites a
             manifest, and a re-sample means a NEW migration id.
  * ARCH-06  权威提交结果与投影结果分开持久表达: activation/rollback
             journal the commit; the projection keeps its own checkpoint;
             a committed-but-unprojected world is ``pending``, never
             silent; late projections refuse on a changed store snapshot.
  * ARCH-07  rollback export re-renders from the FROZEN FULL JSON store
             (never from the existing projection as the sole source),
             verifies reverse-representability through the independent
             old-parser, and preserves idempotency identity (operation
             markers), numbering state (max DEC id) and guard state (no
             other file is touched).  Only storage-format rollback is
             promised — never an old-binary rollback.
  * ARCH-08  nothing here updates a guard baseline; the guard's own
             consume transaction remains the only baseline writer
             (FEAT-060 R2) — recorded so the proof pack can assert it.
  * ARCH-09  lock release / cancel validates owner token + epoch; a
             cancel from a session that lost ownership refuses and never
             releases a newer holder's state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PurePosixPath

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

# Reused primitives (single lock/atomic-write source discipline).
from contracts import ERROR_CODE_DISPOSITIONS  # noqa: E402
from governance_store import (  # noqa: E402
    LEDGER_FILE_NAME as OPS_LEDGER_FILE,
    StoreError,
    _TargetLock,
    _atomic_write_bytes,
    _decode_utf8,
    _line_ending_of,
    _load_ledger,
    _validate_locks_schema,
)
import decision_repository as drepo  # noqa: E402
from decision_repository import _read_input_bytes  # noqa: E402
import write_guard_state as guard_state  # noqa: E402

__all__ = [
    "COMMANDS",
    "build_parser",
    "main",
]

VERIFY_SCRIPT = Path(__file__).resolve().parent / "decision_migration_verify.py"

_JOURNAL_INTENT = "intent"
_JOURNAL_COMMITTED = "committed"
_JOURNAL_FINALIZED = "finalized"
_JOURNAL_ROLLBACK_VERIFIED = "rollback_export_verified"


def _fail(payload):
    raise StoreError(payload)


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _migration_dir(governance_dir, migration_id) -> Path:
    return drepo.migration_root(governance_dir) / migration_id


def _read_json(path: Path, *, what: str, allow_missing=False) -> dict | None:
    try:
        if allow_missing:
            # Only an absent directory entry is optional. A dangling link is
            # present, so its failed open must reach the refusal below.
            try:
                path.lstat()
            except FileNotFoundError:
                return None
            if not path.is_file():
                _fail({
                    "code": "manual_intervention",
                    "detail": f"{path} ({what}) must be a readable regular JSON file",
                })
        document = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        _fail({
            "code": "manual_intervention",
            "detail": f"{path} does not exist — {what} is required "
                      f"(crash/concurrency case ⑩: a missing gate input is "
                      f"a loud refusal, never a pass)",
        })
    except OSError as exc:
        _fail({
            "code": "manual_intervention",
            "detail": f"cannot read {path} ({what}): {exc}",
        })
    except ValueError as exc:
        _fail({
            "code": "manual_intervention",
            "detail": f"{path} is not valid UTF-8 JSON ({exc}) — {what} "
                      f"unreadable is a loud failure",
        })
    if not isinstance(document, dict):
        _fail({
            "code": "manual_intervention",
            "detail": f"{path} — {what} must contain a JSON object",
        })
    return document


def _require_authority(governance_dir, *, state=None, migration_id=None,
                       owner_token=None) -> dict:
    """Fail-closed authority gate for controller commands (ARCH-01/09)."""
    authority = drepo.load_authority(governance_dir)
    if state is not None and authority["state"] != state:
        _fail({
            "code": "illegal_transition",
            "detail": f"authority state is {authority['state']}, command "
                      f"requires {state}",
            "observed_state": authority["state"],
        })
    if migration_id is not None \
            and authority.get("migration_id") != migration_id:
        _fail({
            "code": "revision_conflict",
            "detail": f"authority migration_id {authority.get('migration_id')!r}"
                      f" != command migration_id {migration_id!r} — a "
                      f"stale or foreign migration may not act on this "
                      f"world",
        })
    if owner_token is not None:
        if authority.get("owner_token") != owner_token:
            # ARCH-09: a cancel/release whose token does not match the
            # persisted owner refuses — and does NOT release whatever a
            # newer owner now holds.
            _fail({
                "code": "operation_id_conflict",
                "detail": "owner token mismatch — this session no longer "
                          "owns the migration state; refusing without "
                          "releasing the current owner's state (ARCH-09)",
            })
    return authority


_LOCK_DISPOSITION_FIELDS = {
    "operation_id", "operation_sha256", "release_operation_id", "release_sha256",
    "approved_by", "reason",
}
_OPERATION_ID = re.compile(r"op-[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _operation_digest(entry):
    return _sha256_hex(json.dumps(entry, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode("utf-8"))


def _lock_disposition_request(path, migration_id):
    if path is None:
        return None
    raw = _read_input_bytes(Path(path))
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        _fail({"code": "schema_violation", "detail": f"unreadable lock disposition receipt: {exc}"})
    if (not isinstance(doc, dict) or set(doc) != {"schema_version", "migration_id", "entries"}
            or type(doc["schema_version"]) is not int or doc["schema_version"] != 1
            or doc["migration_id"] != migration_id or not isinstance(doc["entries"], list)
            or not doc["entries"]):
        _fail({"code": "schema_violation",
               "detail": "lock disposition receipt requires schema_version 1, this migration_id and entries"})
    return {"receipt_sha256": _sha256_hex(raw), "entries": doc["entries"]}


def _is_effect_path(path):
    if not isinstance(path, str) or not path or any(ch in path for ch in "\\:\0"):
        return False
    portable = PurePosixPath(path)
    return bool(portable.parts) and not portable.is_absolute() and ".." not in portable.parts and portable.as_posix() == path


def _staged_added_paths(entry, task_id):
    """Recognize only a lock amend that added paths, with all preimages."""
    pre, post = entry.get("baseline_effects"), entry.get("pending_effects")
    if (not isinstance(pre, dict) or not isinstance(post, dict)
            or set(pre) != {"file_locks", "active_tasks"} or set(post) != set(pre)):
        return set()
    previous_files, added_files = pre.get("file_locks"), post.get("file_locks")
    if not isinstance(previous_files, dict) or not isinstance(added_files, dict):
        return set()
    paths = set(added_files)
    if (not paths or paths != previous_files.keys() or any(
            not _is_effect_path(path) or previous_files[path] != {}
            or not isinstance(effect, dict) or effect.get("locked_by") != task_id
            or effect.get("locked_at") != entry.get("recorded_at")
            for path, effect in added_files.items())):
        return set()
    for snapshot in (pre, post):
        tasks = snapshot.get("active_tasks")
        if not isinstance(tasks, dict) or set(tasks) != {task_id} or not isinstance(tasks[task_id], dict):
            return set()
    previous_task, added_task = pre["active_tasks"][task_id], post["active_tasks"][task_id]
    paths_fields = {"target_files", "files"}
    if ({key: value for key, value in previous_task.items() if key not in paths_fields}
            != {key: value for key, value in added_task.items() if key not in paths_fields}):
        return set()
    for field in paths_fields:
        before, after = previous_task.get(field), added_task.get(field)
        if (not isinstance(before, list) or not isinstance(after, list)
                or not all(_is_effect_path(path) for path in before + after)
                or set(before) & paths or set(before) | paths != set(after)):
            return set()
    return paths


def _ordered_release(staged, release):
    try:
        staged_at = datetime.fromisoformat(staged["updated_at"])
        released_at = datetime.fromisoformat(release["recorded_at"])
        return (datetime.fromisoformat(staged["recorded_at"]) <= staged_at < released_at
                <= datetime.fromisoformat(release["updated_at"]))
    except (TypeError, ValueError, KeyError):
        return False


def _intervening_dispatch_boundary(operations, selected_release, pending, release):
    for key, item in operations.items():
        if (key == selected_release or not isinstance(item, dict)
                or item.get("task_id") != pending["task_id"] or item.get("status") != "ok"
                or item.get("command") not in ("locks-release", "locks-acquire", "agent-locks-acquire")):
            continue
        try:
            staged = datetime.fromisoformat(pending["updated_at"])
            terminal = datetime.fromisoformat(release["recorded_at"])
            boundary = datetime.fromisoformat(item["recorded_at"])
        except (TypeError, ValueError, KeyError):
            return True
        if staged <= boundary <= terminal:
            return True
    return False


def _verify_lock_dispositions(governance_dir, witness):
    """Check explicit per-operation approval against real terminal records.

    The caller holds the dispatch and ops locks. This certifies historical
    supersession for this migration, with no edits to the writer's ledger.
    """
    ledger = _load_ledger(governance_dir)
    locks_file = governance_dir / "agent-locks.json"
    locks = _read_json(locks_file, what="lock disposition live dispatch state")
    hot_operations = ledger.get("operations")
    active, file_locks = locks.get("active_tasks"), locks.get("file_locks")
    if (not all(isinstance(value, dict) for value in (hot_operations, active, file_locks))
            or _validate_locks_schema(locks)):
        _fail({"code": "manual_intervention", "detail": "malformed lock disposition source state"})
    # D11b/B5: archived tasks' receipts live in the cold receipts store; the
    # hot+cold merged view is the completion-credential source for migration.
    try:
        import receipt_sealing
        cold_operations = receipt_sealing.all_cold_operations(governance_dir)
    except Exception as exc:  # noqa: BLE001 — fail closed on damaged cold store
        _fail({"code": "manual_intervention",
               "detail": f"cold receipts unreadable: {exc}"})
    operations = dict(cold_operations)
    operations.update(hot_operations)
    seen = set()
    for entry in witness["entries"]:
        if (not isinstance(entry, dict) or set(entry) != _LOCK_DISPOSITION_FIELDS
                or any(not isinstance(value, str) or not value.strip() for value in entry.values())
                or not all(_OPERATION_ID.fullmatch(entry[key]) for key in ("operation_id", "release_operation_id"))
                or not all(_SHA256.fullmatch(entry[key]) for key in ("operation_sha256", "release_sha256"))):
            _fail({"code": "schema_violation", "detail": "invalid lock disposition entry"})
        op_id, release_id = entry["operation_id"], entry["release_operation_id"]

        def refuse(detail):
            _fail({"code": "manual_intervention", "detail": f"lock disposition {op_id}: {detail}"})

        pending, release = operations.get(op_id), operations.get(release_id)
        if op_id in seen or not isinstance(pending, dict) or _operation_digest(pending) != entry["operation_sha256"]:
            refuse("duplicate approval or pending entry digest mismatch")
        if not isinstance(release, dict) or _operation_digest(release) != entry["release_sha256"]:
            refuse("release entry digest mismatch")
        task_id = pending.get("task_id")
        staged_result, finished_result = pending.get("result"), release.get("result")
        if (pending.get("schema_version") != 1 or pending.get("command") != "locks-amend"
                or pending.get("status") != "pending" or not isinstance(task_id, str) or not task_id
                or not isinstance(staged_result, dict) or staged_result.get("operation_id") != op_id
                or staged_result.get("code") != "ok" or staged_result.get("execution") is not None
                or staged_result.get("new_revision") is not None):
            refuse("approval requires a pending lock amend")
        paths = _staged_added_paths(pending, task_id)
        if not paths:
            refuse("approval requires exact preimages of added locks and task membership")
        if (release.get("schema_version") != 1 or release.get("command") != "locks-release"
                or release.get("status") != "ok" or release.get("task_id") != task_id
                or not isinstance(finished_result, dict) or finished_result.get("operation_id") != release_id
                or finished_result.get("code") != "ok" or finished_result.get("execution") != "succeeded"
                or not _ordered_release(pending, release)):
            refuse("same-task release must be successful and later than the staged transaction")
        if _intervening_dispatch_boundary(operations, release_id, pending, release):
            refuse("another dispatch acquire or release intervened before the designated release")
        released = release.get("released_files")
        if (not isinstance(released, list) or not all(_is_effect_path(path) for path in released)
                or not paths.issubset(released)):
            refuse("released paths do not cover the staged additions")
        if task_id in active or paths & file_locks.keys() or any(
                lock.get("locked_by") == task_id for lock in file_locks.values()):
            refuse("live dispatch state contradicts the completed release")
        seen.add(op_id)
    return seen, _sha256_hex(_read_input_bytes(locks_file))


def _hold_transaction_sources(stack, governance_dir, witness, timeout_seconds):
    """Use the native writer lock domains until the authority transition completes."""
    if witness is not None:
        stack.enter_context(_TargetLock(governance_dir / "agent-locks.json", timeout_seconds))
    for name in (OPS_LEDGER_FILE, guard_state.LEDGER_FILE_NAME):
        stack.enter_context(_TargetLock(governance_dir / name, timeout_seconds))
    if witness is None:
        return set(), None
    return _verify_lock_dispositions(governance_dir, witness)


def _require_ledger_file_if_present(path):
    # Native first-run readers return an empty ledger when is_file() is
    # false. Only a genuinely absent entry qualifies during migration.
    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        _fail({"code": "manual_intervention", "detail": f"cannot inspect {path}: {exc}"})
    if not path.is_file():
        _fail({"code": "manual_intervention", "detail": f"{path} must be a readable regular JSON file"})


def _scan_pending_transactions(governance_dir, disposed=()) -> list:
    """ARCH-02 closure input, using the same ledger validation as the native writers."""
    ops_path = governance_dir / OPS_LEDGER_FILE
    guard_path = governance_dir / guard_state.LEDGER_FILE_NAME
    for path in (ops_path, guard_path):
        _require_ledger_file_if_present(path)
    ops = _load_ledger(governance_dir)
    # Older readers tolerate missing top-level metadata. An explicitly
    # incompatible version must never be interpreted against this schema.
    if "schema_version" in ops and (type(ops["schema_version"]) is not int
                                    or ops["schema_version"] != 1):
        _fail({"code": "manual_intervention",
               "detail": f"{ops_path} carries an unsupported schema_version"})
    try:
        import receipt_sealing
        cold_ops = receipt_sealing.all_cold_operations(governance_dir)
    except Exception as exc:  # noqa: BLE001 — fail closed on damaged cold store
        _fail({"code": "manual_intervention",
               "detail": f"cold receipts unreadable: {exc}"})
    all_ops = dict(cold_ops)
    all_ops.update(ops["operations"])
    issues = [
        f"ops ledger: operation {op_id} ({entry.get('command')}) is still pending — "
        "classify or resolve it before freezing decision writes"
        for op_id, entry in all_ops.items()
        if isinstance(entry, dict) and entry.get("status") == "pending"
        and op_id not in disposed
    ]
    guard, issue = guard_state.load_ledger(governance_dir)
    if issue is not None:
        issues.append(f"{guard_path}: guard violations ledger unreadable — {issue['detail']}")
    elif guard.get("pending_txn") is not None:
        issues.append("guard violations ledger carries a pending transaction "
                      "(FEAT-060) — resume or resolve it before freezing")
    return issues

def _frozen_md_digest(authority) -> str:
    frozen = authority.get("frozen") or {}
    digest = frozen.get("input_digest")
    if not digest:
        _fail({
            "code": "manual_intervention",
            "detail": "authority marker carries no frozen input digest — "
                      "the freeze record is incomplete; refusing",
        })
    return digest


def _run_verifier(args, *, timeout_seconds=120.0) -> dict:
    """Run the Layer-6 verifier as a SUBPROCESS (ARCH-04: the verification
    environment must not import the new implementation — in-process
    import would put the controller/repository modules into the verdict's
    own environment report, self-signing the independence declaration).
    ``-X utf8`` pins the child's stdio encoding regardless of the console
    locale — the verdict carries CJK text and a GBK console would
    otherwise mojibake it into the retained proof pack (FIX-278 caliber)."""
    cmd = [sys.executable, "-X", "utf8", str(VERIFY_SCRIPT)] + args
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _fail({
            "code": "manual_intervention",
            "detail": f"independent verifier timed out after "
                      f"{timeout_seconds}s: {' '.join(args[:2])}…",
        })
    if proc.returncode not in (0, 1):
        _fail({
            "code": "manual_intervention",
            "detail": f"independent verifier failed to run (exit "
                      f"{proc.returncode}): {proc.stderr.strip()[:400]}",
        })
    try:
        return json.loads(proc.stdout)
    except ValueError:
        _fail({
            "code": "manual_intervention",
            "detail": f"independent verifier produced non-JSON output: "
                      f"{proc.stdout.strip()[:200]!r}",
        })


# ── freeze (C1-ARCH-02) ──────────────────────────────────────────────────────


def freeze(*, governance_dir, migration_id, lock_dispositions=None, timeout_seconds=10.0):
    """MD_ACTIVE → CUTOVER_FROZEN with the four closure conditions checked
    and RECORDED (not assumed)."""
    governance_dir = Path(governance_dir)
    if not migration_id or not isinstance(migration_id, str):
        _fail({"code": "schema_violation",
               "detail": "--migration-id is required"})
    authority = drepo.load_authority(governance_dir)
    if authority["state"] != drepo.STATE_MD_ACTIVE:
        _fail({
            "code": "illegal_transition",
            "detail": f"freeze requires {drepo.STATE_MD_ACTIVE}, world is "
                      f"{authority['state']}",
        })
    md_target = governance_dir / drepo.MD_FILE_NAME
    md_bytes = _read_input_bytes(md_target)
    _decode_utf8(md_target, md_bytes)
    current_digest = _sha256_hex(md_bytes)

    # Closure ④ input fixed — the origin manifest was produced by the
    # independent read-only sampler and pins EXACTLY these bytes.
    manifest_path = _migration_dir(governance_dir, migration_id) \
        / "input-manifest.json"
    manifest = _read_json(manifest_path, what="origin input manifest "
                          "(produce it with decision_migration_verify.py "
                          "sample — the controller never writes it, "
                          "ARCH-03)")
    origin_digest = _sha256_hex(_read_input_bytes(manifest_path))
    if manifest.get("migration_id") != migration_id:
        _fail({
            "code": "revision_conflict",
            "detail": f"manifest migration_id {manifest.get('migration_id')!r}"
                      f" != requested {migration_id!r} — re-sampling means "
                      f"a NEW migration id (ARCH-03)",
        })
    if manifest.get("produced_by") != "decision_migration_verify.sample":
        _fail({
            "code": "manual_intervention",
            "detail": "origin manifest was not produced by the independent "
                      "sampler — independence rule ① requires the "
                      "verification-side provenance",
        })
    manifest_files = manifest.get("files") or {}
    md_entry = manifest_files.get(drepo.MD_FILE_NAME) or {}
    if md_entry.get("sha256") != current_digest:
        _fail({
            "code": "revision_conflict",
            "detail": "decision-log.md changed since the origin manifest "
                      "was sampled — the input set is not fixed; re-sample "
                      "under a NEW migration id (双向摘要 gate, 方向 "
                      "manifest→current)",
        })

    witness = _lock_disposition_request(lock_dispositions, migration_id)
    if witness is None:
        pending = _scan_pending_transactions(governance_dir)
        if pending:
            _fail({"code": "manual_intervention",
                   "detail": "freeze refused — unresolved transactions: " + "; ".join(pending)})
    owner_token = uuid.uuid4().hex
    with _TargetLock(md_target, timeout_seconds), ExitStack() as locks:
        disposed, locks_digest = _hold_transaction_sources(
            locks, governance_dir, witness, timeout_seconds)
        pending = _scan_pending_transactions(governance_dir, disposed)
        if pending:
            _fail({"code": "manual_intervention",
                   "detail": "freeze refused — unresolved transactions: " + "; ".join(pending)})
        # Holding the md target lock IS the convergence proof for md
        # appends: an in-flight writer holds the same lock, so acquiring
        # it means none is mid-write.  Re-check the digest INSIDE the lock.
        inside_digest = _sha256_hex(_read_input_bytes(md_target))
        if inside_digest != current_digest:
            _fail({
                "code": "revision_conflict",
                "detail": "decision-log.md changed while acquiring the "
                          "freeze lock — retry the freeze",
            })

        if _sha256_hex(_read_input_bytes(manifest_path)) != origin_digest:
            _fail({"code": "revision_conflict", "detail": "origin manifest changed while acquiring the freeze lock"})

        def mutate(doc):
            doc["migration_id"] = migration_id
            doc["manifest_digest"] = origin_digest
            doc["frozen"] = {
                "input_digest": inside_digest,
                "manifest_file": str(manifest_path),
                "closure": {
                    "writes_rejected": True,
                    "writes_rejected_mechanism":
                        "authority state CUTOVER_FROZEN — the write "
                        "service refuses before touching any file",
                    "inflight_converged": True,
                    "inflight_converged_mechanism":
                        "md target lock acquired (mutual exclusion with "
                        "in-flight appends) + ledger scan clean",
                    "ops_classified": True,
                    "ops_classified_mechanism":
                        "governance-store-ops.json + guard violations "
                        "ledger scanned: zero pending transactions",
                    "input_fixed": True,
                    "input_fixed_mechanism":
                        "origin manifest digest == frozen md bytes "
                        "(independent sampler provenance)",
                },
                "frozen_at": _now_iso(),
            }
            if witness is not None:
                doc["frozen"]["lock_dispositions"] = {**witness, "dispatch_sha256": locks_digest}
                doc["frozen"]["closure"]["ops_classified_mechanism"] = (
                    "all pending entries checked; the recorded approvals bind exact superseded "
                    "lock amendments and terminal releases without rewriting the ops ledger")
            return doc

        doc = drepo.write_authority_transition(
            governance_dir,
            from_state=drepo.STATE_MD_ACTIVE,
            to_state=drepo.STATE_CUTOVER_FROZEN,
            expected_epoch=authority["epoch"],
            mutate=mutate, owner_token=owner_token,
            timeout_seconds=timeout_seconds)
    return {
        "code": "ok", "error": False,
        "operation": "freeze", "migration_id": migration_id,
        "state": doc["state"], "epoch": doc["epoch"],
        "owner_token": owner_token,
        "frozen_input_digest": inside_digest,
        "closure": doc["frozen"]["closure"],
        "detail": "decision writes are now FROZEN (CUTOVER_FROZEN) — "
                  "activation requires the independent proof pack (PASS) "
                  "and the owner token",
    }


# ── shadow conversion (C1 step ④) ────────────────────────────────────────────


def shadow(*, governance_dir, migration_id, accept_variants=None,
           accept_duplicates=None, accept_errata=None, timeout_seconds=10.0):
    """Convert the frozen md world into the candidate JSON store WITHOUT
    activating anything (pure format conversion — no content judgment)."""
    governance_dir = Path(governance_dir)
    authority = _require_authority(
        governance_dir, state=drepo.STATE_CUTOVER_FROZEN,
        migration_id=migration_id)
    migration_dir = _migration_dir(governance_dir, migration_id)
    md_target = governance_dir / drepo.MD_FILE_NAME
    frozen_digest = _frozen_md_digest(authority)
    md_bytes = _read_input_bytes(md_target)
    text = _decode_utf8(md_target, md_bytes)
    if _sha256_hex(md_bytes) != frozen_digest:
        _fail({
            "code": "revision_conflict",
            "detail": "decision-log.md no longer matches the frozen input "
                      "digest — the freeze window was violated; restart "
                      "the migration under a NEW migration id (冻结窗截断"
                      "收敛语义 = 完整性失败重启, 不视为已切换)",
        })
    items = drepo.classify_md_document(text)
    acceptances = {}
    for raw in (accept_variants or []):
        dec_id, sep, note = raw.partition(":")
        if not sep or not dec_id.startswith(drepo.DEC_PREFIX):
            _fail({
                "code": "schema_violation",
                "detail": f"--accept-variant expects 'DEC-n:note', got "
                          f"{raw!r}",
            })
        acceptances[dec_id] = note
    duplicate_acceptances = {}
    for raw in (accept_duplicates or []):
        dec_id, sep, note = raw.partition(":")
        if not sep or not dec_id.startswith(drepo.DEC_PREFIX):
            _fail({
                "code": "schema_violation",
                "detail": f"--accept-duplicate expects 'DEC-n:note', got "
                          f"{raw!r}",
            })
        duplicate_acceptances[dec_id] = note
    erratum_acceptances = {}
    for raw in (accept_errata or []):
        erratum_id, sep, note = raw.partition(":")
        if not sep or not note.strip() or erratum_id in erratum_acceptances:
            _fail({"code": "schema_violation",
                   "detail": f"--accept-erratum requires one nonempty note per erratum ID: {raw!r}"})
        erratum_acceptances[erratum_id] = note
    store = drepo.build_store_from_document(
        items, variant_acceptances=acceptances, duplicate_acceptances=duplicate_acceptances,
        erratum_acceptances=erratum_acceptances)
    if erratum_acceptances:
        ending = _line_ending_of(md_bytes)
        rendered = drepo.render_markdown(store).replace("\n", ending).encode("utf-8")
        if rendered != md_bytes:
            _fail({"code": "schema_violation",
                   "detail": "historical errata migration cannot reproduce the exact input bytes "
                             "(including line endings and final newline)"})
    coverage = {}
    for item in items:
        coverage[item["kind"]] = coverage.get(item["kind"], 0) + 1
    shadow_dir = migration_dir / "shadow"
    shadow_dir.mkdir(parents=True, exist_ok=True)
    shadow_path = shadow_dir / drepo.JSON_STORE_FILE
    _atomic_write_bytes(
        shadow_path, (json.dumps(store, ensure_ascii=False, indent=2)
                      + "\n").encode("utf-8"))
    drepo.load_json_store(shadow_path)
    report = {
        "migration_id": migration_id,
        "frozen_input_digest": frozen_digest,
        "line_coverage": coverage,
        "record_count": len(store["records"]),
        "variant_acceptances": acceptances,
        "duplicate_acceptances": duplicate_acceptances,
        **({"erratum_acceptances": erratum_acceptances} if erratum_acceptances else {}),
        "shadow_digest": _sha256_hex(shadow_path.read_bytes()),
        "note": "历史勘正不混入格式转换 — cells/row_raw 逐字保留; 内容差异"
                "由独立校验器按旧解析器裁决 (independence rule ①)",
    }
    _atomic_write_bytes(
        migration_dir / "shadow-report.json",
        (json.dumps(report, ensure_ascii=False, indent=2)
         + "\n").encode("utf-8"))
    return {"code": "ok", "error": False, "operation": "shadow",
            "migration_id": migration_id, **report}


# ── independent verification gate (ARCH-04) ─────────────────────────────────


def verify(*, governance_dir, migration_id):
    """Run the Layer-6 verifier subprocess and RETAIN its verdict."""
    governance_dir = Path(governance_dir)
    _require_authority(governance_dir, migration_id=migration_id)
    migration_dir = _migration_dir(governance_dir, migration_id)
    verdict = _run_verifier([
        "verify", "--gov-dir", str(governance_dir),
        "--migration-id", migration_id,
        "--migration-root", str(drepo.migration_root(governance_dir)),
    ])
    verdict_path = migration_dir / "verify-verdict.json"
    verdict_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(
        verdict_path, (json.dumps(verdict, ensure_ascii=False, indent=2)
                       + "\n").encode("utf-8"))
    return {"code": "ok", "error": False, "operation": "verify",
            "migration_id": migration_id,
            "verdict": verdict.get("verdict"),
            "verdict_path": str(verdict_path)}


# ── activate (the single linearization point) ────────────────────────────────


def _require_sampled_archive(governance_dir, manifest):
    """Refuse an archive or index that changed after the independent sample."""
    sampled = {rel: entry for rel, entry in manifest["files"].items() if rel.startswith("archive/")}
    observed = {path.relative_to(governance_dir).as_posix()
                for path in (governance_dir / "archive/decisions").glob("*.md")}
    index = governance_dir / "archive/index.md"
    if index.exists() or index.is_symlink():
        observed.add("archive/index.md")
    if observed != sampled.keys():
        _fail({"code": "revision_conflict",
               "detail": "sampled decision archive file set changed before activation"})
    for relative, entry in sampled.items():
        path = governance_dir / relative
        if (not _is_effect_path(relative)
                or path.resolve() != governance_dir.resolve() / relative
                or _sha256_hex(_read_input_bytes(path)) != entry.get("sha256")):
            _fail({"code": "revision_conflict",
                   "detail": f"sampled decision archive input changed before activation: {relative}"})


def activate(*, governance_dir, migration_id, owner_token,
             timeout_seconds=10.0):
    """CUTOVER_FROZEN → JSON_ACTIVE.  Crash/concurrency cases ①②⑧⑩ live
    here and in the resume branches below."""
    governance_dir = Path(governance_dir)
    if not owner_token:
        _fail({"code": "schema_violation",
               "detail": "--owner-token is required (the freeze returned "
                         "it; ARCH-09)"})
    authority = drepo.load_authority(governance_dir)
    migration_dir = _migration_dir(governance_dir, migration_id)
    journal_path = migration_dir / "journal.json"
    shadow_path = migration_dir / "shadow" / drepo.JSON_STORE_FILE
    md_target = governance_dir / drepo.MD_FILE_NAME
    json_target = governance_dir / drepo.JSON_STORE_FILE

    # ── Resume judging the WORLD first (case ②: flipped but response
    #    lost; case ⑧: rolled back later — the marker/history decides).──
    if authority["state"] == drepo.STATE_JSON_ACTIVE:
        if authority.get("migration_id") == migration_id \
                and authority.get("owner_token") == owner_token:
            journal = _load_journal(journal_path)
            if journal.get("phase") == _JOURNAL_FINALIZED:
                return {"code": "ok", "error": False, "operation":
                        "activate", "migration_id": migration_id,
                        "resumed": "already_finalized",
                        "state": authority["state"],
                        "epoch": authority["epoch"]}
            _finalize_activation(governance_dir, migration_id,
                                 journal_path, timeout_seconds)
            return {"code": "ok", "error": False, "operation": "activate",
                    "migration_id": migration_id,
                    "resumed": "finalized_after_flip",
                    "state": authority["state"],
                    "epoch": authority["epoch"]}
        _fail({
            "code": "revision_conflict",
            "detail": f"world is JSON_ACTIVE under migration "
                      f"{authority.get('migration_id')!r} — this activate "
                      f"request ({migration_id!r}) is not its owner",
        })

    _require_authority(governance_dir, state=drepo.STATE_CUTOVER_FROZEN,
                       migration_id=migration_id, owner_token=owner_token)
    authority = drepo.load_authority(governance_dir)

    # Gate ⑩ — the independent proof pack must exist, PASS, and be bound
    # to THIS migration and THIS manifest.
    verdict = _read_json(migration_dir / "verify-verdict.json",
                         what="independent verify verdict")
    if verdict.get("verdict") != "PASS":
        _fail({
            "code": "manual_intervention",
            "detail": f"independent proof verdict is "
                      f"{verdict.get('verdict')!r} — activation requires "
                      f"PASS (a FAILED or missing proof never activates)",
        })
    if verdict.get("migration_id") != migration_id:
        _fail({
            "code": "revision_conflict",
            "detail": "verify verdict belongs to a different migration_id",
        })
    manifest_path = migration_dir / "input-manifest.json"
    manifest_bytes = _read_input_bytes(manifest_path)
    manifest_digest = _sha256_hex(manifest_bytes)
    if manifest_digest != authority.get("manifest_digest"):
        _fail({"code": "revision_conflict",
               "detail": "origin manifest digest differs from the frozen evidence"})
    if verdict.get("manifest_digest") != manifest_digest:
        _fail({
            "code": "revision_conflict",
            "detail": "verify verdict was produced against a different "
                      "manifest (stale evidence — case ⑩)",
        })

    _require_sampled_archive(governance_dir, json.loads(manifest_bytes.decode("utf-8")))

    # Completeness gate (双向摘要复核, 方向 frozen→current): the md world
    # must still be exactly the frozen input.
    frozen_digest = _frozen_md_digest(authority)
    md_bytes = _read_input_bytes(md_target)
    if _sha256_hex(md_bytes) != frozen_digest:
        _fail({
            "code": "manual_intervention",
            "detail": "decision-log.md diverged from the frozen input "
                      "digest — freeze-window completeness FAILED; per "
                      "version-plan C1⑤ this migration is NOT switched: "
                      "restart under a NEW migration id (no automatic "
                      "rollback, no continued writes)",
        })

    # Candidate identity — the shadow store is the only content source and
    # must revalidate under the pinned shadow digest.
    shadow_report = _read_json(migration_dir / "shadow-report.json",
                               what="shadow report")
    store_bytes = _read_input_bytes(shadow_path)
    if _sha256_hex(store_bytes) != verdict.get("shadow_digest"):
        _fail({"code": "revision_conflict",
               "detail": "shadow store does not match the independently verified digest"})
    if _sha256_hex(store_bytes) != shadow_report.get("shadow_digest"):
        _fail({
            "code": "manual_intervention",
            "detail": "shadow store digest drifted from its report — "
                      "re-run the shadow conversion",
        })
    drepo.load_json_store(shadow_path)

    # Three-phase recoverable transaction (FEAT-060 pattern).
    expected_store_bytes = (json.dumps(
        json.loads(store_bytes.decode("utf-8")),
        ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    witness = authority["frozen"].get("lock_dispositions")
    if verdict.get("lock_dispositions") != witness:
        _fail({"code": "revision_conflict",
               "detail": "frozen lock dispositions do not match the independent verification"})
    with _TargetLock(json_target, timeout_seconds), ExitStack() as locks:
        disposed, _ = _hold_transaction_sources(locks, governance_dir, witness, timeout_seconds)
        pending = _scan_pending_transactions(governance_dir, disposed)
        if pending:
            _fail({"code": "manual_intervention",
                   "detail": "activation refused — unresolved transactions: " + "; ".join(pending)})
        _write_journal(journal_path, {
            "phase": _JOURNAL_INTENT,
            "migration_id": migration_id,
            "store_digest": _sha256_hex(expected_store_bytes),
            "frozen_input_digest": frozen_digest,
            "manifest_digest": manifest_digest,
            "started_at": _now_iso(),
        })
        if json_target.is_file():
            existing = _read_input_bytes(json_target)
            if _sha256_hex(existing) != _sha256_hex(expected_store_bytes):
                _fail({
                    "code": "manual_intervention",
                    "detail": "decision-store.json already exists with "
                              "DIFFERENT content — refusing (a candidate "
                              "store never overwrites an existing store "
                              "silently)",
                })
            # case ①: candidate already on disk — idempotent rewrite path.
        _atomic_write_bytes(json_target, expected_store_bytes)
        reread = drepo.load_json_store(json_target)
        if len(reread["records"]) != len(json.loads(
                expected_store_bytes.decode("utf-8"))["records"]):
            _fail({
                "code": "manual_intervention",
                "detail": "post-write reread: store record count "
                          "mismatch",
            })
        _write_journal(journal_path, {
            "phase": _JOURNAL_COMMITTED,
            "migration_id": migration_id,
            "store_digest": _sha256_hex(expected_store_bytes),
            "committed_at": _now_iso(),
        })
        doc = drepo.write_authority_transition(
            governance_dir,
            from_state=drepo.STATE_CUTOVER_FROZEN,
            to_state=drepo.STATE_JSON_ACTIVE,
            expected_epoch=authority["epoch"],
            mutate=lambda d: {**d,
                              "content_digest":
                                  _sha256_hex(expected_store_bytes)},
            owner_token=owner_token, timeout_seconds=timeout_seconds)
        # ── LINEARIZATION POINT REACHED: json is authoritative. ──

    _finalize_activation(governance_dir, migration_id, journal_path,
                         timeout_seconds)
    return {"code": "ok", "error": False, "operation": "activate",
            "migration_id": migration_id,
            "state": doc["state"], "epoch": doc["epoch"],
            "store_digest": _sha256_hex(expected_store_bytes),
            "resumed": False}


def _load_journal(journal_path: Path) -> dict:
    if not journal_path.is_file():
        _fail({
            "code": "manual_intervention",
            "detail": f"{journal_path} missing — the activation journal "
                      f"must exist to resume; refusing to guess",
        })
    return _read_json(journal_path, what="activation journal")


def _write_journal(journal_path: Path, doc: dict) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(
        journal_path, (json.dumps(doc, ensure_ascii=False, indent=2)
                       + "\n").encode("utf-8"))


def _finalize_activation(governance_dir, migration_id, journal_path,
                         timeout_seconds) -> None:
    """Post-linearization completion: projection + journal finalize.
    Crash here leaves JSON_ACTIVE + unfinalized journal — the resume path
    re-judges the world and finishes (case ②)."""
    try:
        projection = drepo.project_store_to_markdown(
            governance_dir, reason=f"migration activate {migration_id}",
            timeout_seconds=timeout_seconds)
    except StoreError as exc:
        drepo.write_projection_checkpoint(governance_dir, {
            "status": "pending",
            "reason": f"migration activate {migration_id}",
            "last_error": exc.payload.get("detail"),
            "attempts": 1,
        })
        projection = {"status": "pending"}
    journal = _load_journal(journal_path)
    journal["phase"] = _JOURNAL_FINALIZED
    journal["finalized_at"] = _now_iso()
    journal["projection_status"] = projection.get("status")
    _write_journal(journal_path, journal)


# ── rollback (C1-ARCH-07) ────────────────────────────────────────────────────


def rollback_begin(*, governance_dir, reason, owner_token,
                   timeout_seconds=10.0):
    """JSON_ACTIVE → ROLLBACK_FROZEN (freeze json writes for the export
    + reverse-verification window).

    REVIEW-FEAT-061-CODE-R0 P1-F3/P2: the freeze pins the CURRENT store
    digest (under the json target lock — the same mutual exclusion the
    appends use) so rollback-activate can run the SYMMETRIC bidirectional
    completeness check to activation's frozen→current gate."""
    governance_dir = Path(governance_dir)
    if not reason or not owner_token:
        _fail({"code": "schema_violation",
               "detail": "--reason and --owner-token are required for an audited rollback"})
    authority = _require_authority(
        governance_dir, state=drepo.STATE_JSON_ACTIVE,
        owner_token=owner_token)
    projection = drepo.projection_freshness(governance_dir)
    json_target = governance_dir / drepo.JSON_STORE_FILE
    with _TargetLock(json_target, timeout_seconds):
        frozen_store_digest = _sha256_hex(_read_input_bytes(json_target))
        doc = drepo.write_authority_transition(
            governance_dir,
            from_state=drepo.STATE_JSON_ACTIVE,
            to_state=drepo.STATE_ROLLBACK_FROZEN,
            expected_epoch=authority["epoch"],
            mutate=lambda d: {**d, "frozen": {
                "rollback_reason": reason,
                "projection_status_at_freeze": projection.get("status"),
                "frozen_store_digest": frozen_store_digest,
                "frozen_at": _now_iso(),
            }},
            owner_token=owner_token, timeout_seconds=timeout_seconds)
    return {"code": "ok", "error": False, "operation": "rollback-begin",
            "state": doc["state"], "epoch": doc["epoch"],
            "projection_status_at_freeze": projection.get("status"),
            "frozen_store_digest": frozen_store_digest}


def _rollback_artifact(governance_dir, migration_id, filename):
    if not _is_effect_path(migration_id):
        _fail({"code": "revision_conflict", "detail": "rollback has no valid migration directory"})
    path = _migration_dir(governance_dir, migration_id) / filename
    if path.resolve() != governance_dir.resolve() / path.relative_to(governance_dir):
        _fail({"code": "revision_conflict", "detail": f"rollback artifact path traverses a link: {path}"})
    return path


def _rollback_store_digest(authority, store_path):
    current = _sha256_hex(_read_input_bytes(store_path))
    frozen = (authority.get("frozen") or {}).get("frozen_store_digest")
    if current != frozen:
        _fail({"code": "manual_intervention",
               "detail": "decision-store.json differs from the rollback-frozen digest — writes stay frozen"})
    return current


def _check_rollback_proof(proof, identity):
    if (not isinstance(proof, dict) or proof.get("verdict") != "PASS"
            or any(proof.get(field) != expected for field, expected in identity.items())):
        _fail({"code": "manual_intervention",
               "detail": "independent reverse proof does not match the frozen store and exact rollback export; "
                         "run rollback-export again (writes stay frozen)"})


def _read_current_reverse_proof(governance_dir, migration_id):
    return _run_verifier([
        "reverse-check", "--require-frozen", "--gov-dir", str(governance_dir),
        "--migration-id", migration_id,
        "--migration-root", str(drepo.migration_root(governance_dir)),
    ])


def _rollback_identity(authority, export_path, store_path, store_digest, export_bytes):
    return {
        "tool": "decision_migration_verify.reverse-check",
        "migration_id": authority["migration_id"],
        "rollback_epoch": authority["epoch"],
        "store_backend": "json",
        "store_source": str(store_path),
        "store_digest": store_digest,
        "export_path": str(export_path),
        "export_digest": _sha256_hex(export_bytes),
    }


def rollback_export(*, governance_dir, timeout_seconds=10.0):
    """Export the frozen JSON bytes and retain an independent proof of this exact export."""
    governance_dir = Path(governance_dir).resolve()
    json_target = governance_dir / drepo.JSON_STORE_FILE
    md_target = governance_dir / drepo.MD_FILE_NAME
    with _TargetLock(json_target, timeout_seconds):
        authority = _require_authority(governance_dir, state=drepo.STATE_ROLLBACK_FROZEN)
        migration_id = authority.get("migration_id")
        export_path = _rollback_artifact(governance_dir, migration_id, "rollback-export.md")
        proof_path = _rollback_artifact(governance_dir, migration_id, "reverse-check-verdict.json")
        report_path = _rollback_artifact(governance_dir, migration_id, "rollback-report.json")
        journal_path = _rollback_artifact(governance_dir, migration_id, "rollback-journal.json")
        store_digest = _rollback_store_digest(authority, json_target)
        store = drepo.load_json_store(json_target, expected_digest=store_digest)
        ending = _line_ending_of(_read_input_bytes(md_target)) if md_target.is_file() else "\n"
        body = drepo.render_markdown(store).replace("\n", ending)
        export_bytes = (body if body.endswith(ending) else body + ending).encode("utf-8")
        _atomic_write_bytes(export_path, export_bytes)
        identity = _rollback_identity(authority, export_path, json_target, store_digest, export_bytes)
        reverse = _read_current_reverse_proof(governance_dir, migration_id)
        proof_bytes = (json.dumps(reverse, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _atomic_write_bytes(proof_path, proof_bytes)
        _check_rollback_proof(reverse, identity)
        records = store["records"]
        report = {
            "migration_id": migration_id,
            "rollback_epoch": authority["epoch"],
            "store_digest": store_digest,
            "export_path": str(export_path),
            "export_digest": identity["export_digest"],
            "record_count": len(records),
            "numbering_state_max_dec": max(
                (int(record["id"][len(drepo.DEC_PREFIX):]) for record in records
                 if record["id"][len(drepo.DEC_PREFIX):].isdigit()), default=0),
            "idempotency_identity_preserved": sum(bool(record.get("provenance")) for record in records),
            "reverse_check_verdict": reverse["verdict"],
            "reverse_check_digest": _sha256_hex(proof_bytes),
            "guard_state_note": "guard/基线/其他表文件零触碰 — 仅承诺存储格式回退 (ARCH-07)",
        }
        report_bytes = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _atomic_write_bytes(report_path, report_bytes)
        _write_journal(journal_path, {
            "phase": _JOURNAL_ROLLBACK_VERIFIED,
            "migration_id": migration_id,
            "rollback_epoch": authority["epoch"],
            "report_digest": _sha256_hex(report_bytes),
        })
    return {"code": "ok", "error": False, "operation": "rollback-export", **report}


def _read_rollback_proof(path, *, what):
    raw = _read_input_bytes(path)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        _fail({"code": "manual_intervention", "detail": f"{path} has unreadable {what}: {exc}"})
    if not isinstance(payload, dict):
        _fail({"code": "manual_intervention", "detail": f"{path} has invalid {what}"})
    return payload, _sha256_hex(raw)


def rollback_activate(*, governance_dir, owner_token, timeout_seconds=10.0):
    """Publish only the report-bound bytes independently verified for this frozen epoch."""
    if not owner_token:
        _fail({"code": "schema_violation", "detail": "--owner-token is required for rollback activation"})
    governance_dir = Path(governance_dir).resolve()
    json_target = governance_dir / drepo.JSON_STORE_FILE
    md_target = governance_dir / drepo.MD_FILE_NAME
    with _TargetLock(json_target, timeout_seconds):
        authority = _require_authority(governance_dir, state=drepo.STATE_ROLLBACK_FROZEN,
                                       owner_token=owner_token)
        migration_id = authority.get("migration_id")
        export_path = _rollback_artifact(governance_dir, migration_id, "rollback-export.md")
        proof_path = _rollback_artifact(governance_dir, migration_id, "reverse-check-verdict.json")
        report_path = _rollback_artifact(governance_dir, migration_id, "rollback-report.json")
        journal_path = _rollback_artifact(governance_dir, migration_id, "rollback-journal.json")
        store_digest = _rollback_store_digest(authority, json_target)
        export_bytes = _read_input_bytes(export_path)
        identity = _rollback_identity(authority, export_path, json_target, store_digest, export_bytes)
        report, report_digest = _read_rollback_proof(report_path, what="rollback report")
        proof, proof_digest = _read_rollback_proof(proof_path, what="independent reverse proof")
        journal = _read_json(journal_path, what="verified rollback export journal (run rollback-export first)")
        if (journal.get("phase") not in (_JOURNAL_ROLLBACK_VERIFIED, _JOURNAL_INTENT)
                or journal.get("migration_id") != migration_id
                or journal.get("rollback_epoch") != authority["epoch"]
                or journal.get("report_digest") != report_digest
                or report.get("reverse_check_verdict") != "PASS"
                or report.get("reverse_check_digest") != proof_digest
                or any(report.get(field) != identity[field] for field in (
                    "migration_id", "rollback_epoch", "store_digest", "export_path", "export_digest"))):
            _fail({"code": "revision_conflict",
                   "detail": "rollback export or reports changed after verification; "
                             "run rollback-export again (writes stay frozen)"})
        _check_rollback_proof(proof, identity)
        # Reverify through the independent process under the same JSON lock.
        # The bytes written below are the already captured bytes, never a
        # second read of the mutable export path.
        _check_rollback_proof(_read_current_reverse_proof(governance_dir, migration_id), identity)
        _write_journal(journal_path, {**journal, "phase": _JOURNAL_INTENT,
                                     "export_digest": identity["export_digest"], "started_at": _now_iso()})
        with _TargetLock(md_target, timeout_seconds):
            _atomic_write_bytes(md_target, export_bytes)
            doc = drepo.write_authority_transition(
                governance_dir,
                from_state=drepo.STATE_ROLLBACK_FROZEN,
                to_state=drepo.STATE_MD_ACTIVE,
                expected_epoch=authority["epoch"],
                mutate=lambda current: {**current, "content_digest": identity["export_digest"]},
                owner_token=owner_token, timeout_seconds=timeout_seconds)
        _write_journal(journal_path, {**journal, "phase": _JOURNAL_FINALIZED, "finalized_at": _now_iso()})
    return {"code": "ok", "error": False, "operation": "rollback-activate",
            "state": doc["state"], "epoch": doc["epoch"], "md_digest": identity["export_digest"],
            "note": "JSON store retained on disk as a non-authoritative artifact; md world resumed"}


# ── cancel / status / repair (ARCH-09 / ARCH-06) ────────────────────────────


def cancel(*, governance_dir, migration_id, owner_token):
    """Abort a freeze that has not activated.  ARCH-09: validates owner
    token + epoch; a stale owner's cancel refuses WITHOUT releasing the
    newer owner's state."""
    governance_dir = Path(governance_dir)
    authority = drepo.load_authority(governance_dir)
    if authority["state"] == drepo.STATE_CUTOVER_FROZEN \
            and authority.get("migration_id") != migration_id:
        # A DIFFERENT migration owns the freeze — this cancel must not
        # release it.
        _fail({
            "code": "operation_id_conflict",
            "detail": f"freeze is owned by migration "
                      f"{authority.get('migration_id')!r}, not "
                      f"{migration_id!r} — cancel refuses without "
                      f"releasing another session's lock (ARCH-09)",
        })
    _require_authority(governance_dir, state=drepo.STATE_CUTOVER_FROZEN,
                       migration_id=migration_id, owner_token=owner_token)
    authority = drepo.load_authority(governance_dir)
    doc = drepo.write_authority_transition(
        governance_dir,
        from_state=drepo.STATE_CUTOVER_FROZEN,
        to_state=drepo.STATE_MD_ACTIVE,
        expected_epoch=authority["epoch"],
        mutate=lambda d: {**d, "frozen": None},
        owner_token=owner_token)
    return {"code": "ok", "error": False, "operation": "cancel",
            "migration_id": migration_id, "state": doc["state"],
            "epoch": doc["epoch"],
            "detail": "freeze aborted — md remains authoritative"}


def status(*, governance_dir):
    governance_dir = Path(governance_dir)
    authority = drepo.load_authority(governance_dir)
    freshness = drepo.projection_freshness(governance_dir)
    return {
        "code": "ok", "error": False, "operation": "status",
        "authority": {k: authority.get(k) for k in (
            "state", "backend", "epoch", "generation", "migration_id",
            "manifest_digest")} | {"owner_token_present":
                                       bool(authority.get("owner_token"))},
        "projection_freshness": freshness,
        "store_present": (governance_dir / drepo.JSON_STORE_FILE).is_file(),
        "migration_root": str(drepo.migration_root(governance_dir)),
    }


def project_repair(*, governance_dir, reason, timeout_seconds=10.0):
    """ARCH-06 recovery: re-project md from the CURRENT store (audited
    limited channel — requires a reason, recorded in the checkpoint)."""
    governance_dir = Path(governance_dir)
    _require_authority(governance_dir, state=drepo.STATE_JSON_ACTIVE)
    if not reason:
        _fail({"code": "schema_violation",
               "detail": "--reason is required (audited repair channel)"})
    result = drepo.project_store_to_markdown(
        governance_dir, reason=f"repair: {reason}",
        timeout_seconds=timeout_seconds)
    return {"code": "ok", "error": False, "operation": "project-repair",
            "projection_status": result["status"],
            "md_digest": result.get("md_digest")}


# ── proof pack assembly (ARCH-10) ────────────────────────────────────────────


def proof_pack(*, governance_dir, migration_id, crash_test_report=None):
    """Assemble the minimum proof-pack content (ARCH-10) from the
    retained verifier verdict + controller facts."""
    governance_dir = Path(governance_dir)
    migration_dir = _migration_dir(governance_dir, migration_id)
    verdict = _read_json(migration_dir / "verify-verdict.json",
                         what="verify verdict (run the verify command)")
    authority = drepo.load_authority(governance_dir)
    pack = {
        "migration_id": migration_id,
        "assembled_at": _now_iso(),
        "authority_after": {k: authority.get(k) for k in (
            "state", "backend", "epoch", "generation", "manifest_digest")},
        "independent_verifier_verdict": verdict,
        "controller_facts": {
            "freeze_closure": (authority.get("frozen") or {}).get(
                "closure"),
            "journals": sorted(
                p.name for p in migration_dir.glob("*journal.json")),
            "verdicts": sorted(
                p.name for p in migration_dir.glob("*verdict.json")),
        },
        "crash_test_results": None,
        "independence_declaration_note": "见 verify-verdict 的 "
                                         "independence_declaration 节 — "
                                         "列出共享依赖与残余风险，非只填"
                                         "「独立：是」(ARCH-10)",
    }
    if crash_test_report:
        pack["crash_test_results"] = _read_json(
            Path(crash_test_report),
            what="crash/concurrency validation report")
    pack_path = migration_dir / "proof-pack.json"
    _atomic_write_bytes(
        pack_path, (json.dumps(pack, ensure_ascii=False, indent=2)
                    + "\n").encode("utf-8"))
    return {"code": "ok", "error": False, "operation": "proof-pack",
            "proof_pack_path": str(pack_path),
            "verdict": verdict.get("verdict")}


# ── CLI composition root (module-owned; the engine dispatch face is not
#    grown by this ticket — FEAT-046 precedent) ────────────────────────────


#: S1a A.3: the one remedy for every refusal of this command family.
_REFUSAL_REMEDY = ("按 `cause` 处理后重试；授权状态与迁移新鲜度用本命令的 "
                   "`status` 子命令查看")


def _emit(payload) -> int:
    import json as _json
    # The exit ladder reads the ORIGINAL payload (the envelope may add a
    # disposition for a code that arrived without one).
    if payload.get("error"):
        exit_code = 3 if payload.get("disposition") == "retryable" else 2
    else:
        exit_code = 0
    try:
        if payload.get("error"):
            from cli_diagnostics import envelope_fields
            detail = payload.get("detail")
            members = envelope_fields(
                payload.get("code") or "command_refused",
                detail if detail is not None else payload.get("error"),
                remedy=_REFUSAL_REMEDY)
            for key, value in members.items():
                if value is not None and payload.get(key) is None:
                    payload[key] = value
    except Exception:  # noqa: BLE001 — a refusal must never become a traceback
        pass
    print(_json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


def _run(fn, kwargs):
    try:
        return fn(**kwargs)
    except StoreError as exc:
        payload = dict(exc.payload)
        payload.setdefault("error", True)
        payload.setdefault(
            "disposition", ERROR_CODE_DISPOSITIONS.get(payload.get("code")))
        return payload


def build_parser():
    parser = argparse.ArgumentParser(
        prog="decision_migration.py",
        description="FEAT-061 migration controller — freeze/shadow/verify/"
                    "activate/rollback over the persisted decision-store "
                    "authority state (real cutover requires an authorized "
                    "proof pack; rehearsals run on explicit --gov-dir)")
    parser.add_argument("--gov-dir", required=True,
                        help="governance directory (explicit — no silent "
                             "default touches a host's .governance)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("freeze", help="MD_ACTIVE → CUTOVER_FROZEN")
    p.add_argument("--migration-id", required=True)
    p.add_argument("--lock-dispositions", type=Path,
                   help="per-operation approvals with the exact pending and completed release digests")

    p = sub.add_parser("shadow", help="convert frozen md → candidate JSON")
    p.add_argument("--migration-id", required=True)
    p.add_argument("--accept-variant", action="append", default=[],
                   help="explicit per-ID acceptance for a variant row "
                        "(DEC-n:note)")
    p.add_argument("--accept-duplicate", action="append", default=[],
                   help="explicit per-ID acceptance for a duplicated id "
                        "(DEC-n:note) — BOTH rows are carried verbatim, "
                        "never aggregated")

    p.add_argument("--accept-erratum", action="append", default=[],
                   help="explicit acceptance per historical row (DEC-n①:note), keeping bytes and position")

    p = sub.add_parser("verify", help="run the independent verifier")
    p.add_argument("--migration-id", required=True)

    p = sub.add_parser("activate", help="CUTOVER_FROZEN → JSON_ACTIVE")
    p.add_argument("--migration-id", required=True)
    p.add_argument("--owner-token", required=True)

    p = sub.add_parser("rollback-begin", help="JSON_ACTIVE → ROLLBACK_FROZEN")
    p.add_argument("--owner-token", required=True)
    p.add_argument("--reason", required=True)

    p = sub.add_parser("rollback-export",
                       help="export md from the frozen JSON authority")
    p = sub.add_parser("rollback-activate", help="ROLLBACK_FROZEN → MD_ACTIVE")
    p.add_argument("--owner-token", required=True)

    p = sub.add_parser("cancel", help="abort a freeze (owner token gated)")
    p.add_argument("--migration-id", required=True)
    p.add_argument("--owner-token", required=True)

    sub.add_parser("status", help="authority + freshness report")

    p = sub.add_parser("project-repair",
                       help="re-project md from the current store")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("proof-pack", help="assemble the ARCH-10 pack")
    p.add_argument("--migration-id", required=True)
    p.add_argument("--crash-test-report", default=None)
    return parser


COMMANDS = {
    "freeze": freeze,
    "shadow": shadow,
    "verify": verify,
    "activate": activate,
    "rollback-begin": rollback_begin,
    "rollback-export": rollback_export,
    "rollback-activate": rollback_activate,
    "cancel": cancel,
    "status": status,
    "project-repair": project_repair,
    "proof-pack": proof_pack,
}


def main(argv=None) -> int:
    try:
        # FIX-278 caliber: explicit UTF-8 stdio — a Windows console must
        # never re-decode the structured payloads as GBK.
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — best-effort console hygiene
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    gov_dir = Path(args.gov_dir)
    kwargs = {"governance_dir": gov_dir}
    if args.command in ("freeze", "shadow", "verify", "activate", "cancel",
                        "proof-pack"):
        kwargs["migration_id"] = args.migration_id
    if args.command in ("activate", "rollback-begin", "rollback-activate",
                        "cancel"):
        kwargs["owner_token"] = args.owner_token
    if args.command == "freeze":
        kwargs["lock_dispositions"] = args.lock_dispositions
    if args.command == "shadow":
        kwargs["accept_variants"] = list(args.accept_variant or [])
        kwargs["accept_duplicates"] = list(args.accept_duplicate or [])
        kwargs["accept_errata"] = list(args.accept_erratum or [])
    if args.command == "rollback-begin":
        kwargs["reason"] = args.reason
    if args.command == "project-repair":
        kwargs["reason"] = args.reason
    if args.command == "proof-pack":
        kwargs["crash_test_report"] = args.crash_test_report
    return _emit(_run(COMMANDS[args.command], kwargs))


if __name__ == "__main__":
    sys.exit(main())
