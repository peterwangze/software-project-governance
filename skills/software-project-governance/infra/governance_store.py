"""FEAT-046 — governed writer family for the machine-record store (batch 1).

Three command families over the same governed-write pipeline (version-plan
0.86.0 §2 批 1 / boundary-audit B-3 + B-5 + B-2):

    locks-extend     TTL 延展 for existing ``agent-locks.json`` entries
    locks-amend      field/file amendments for existing dispatch locks
    locks-release    task-anchored release: the active_tasks entry AND every
                     file lock owned by the task (FIX-370 / B-10)
    evidence-append  machine EVD row append into ``evidence-log.md``
    decision-append  machine DEC row append — dual-backend since FEAT-061
                     (md ``decision-log.md`` under MD_ACTIVE authority /
                     ``decision-store.json`` under JSON_ACTIVE authority;
                     routed by the persisted authority marker)

(locks-extend / locks-amend / locks-release are one family over the same
acquire-pipeline schema; evidence-append / decision-append share the append
pipeline.)

Root causes closed here (0.86.0-boundary-audit.md):

  * B-3 — ``acquire_dispatch_locks`` covers acquisition only; every TTL
    extension / file addition was a hand edit of ``agent-locks.json``
    (4 live schema incidents in the 2026-09-19 session).  Both commands
    here reuse the ACQUIRE pipeline's schema semantics (Check 26 field
    shape ``locked_by`` / ``locked_at`` / ``ttl_seconds`` / ``ttl_reason``,
    optional ``expected_new``) — no second schema is defined.
  * B-5 — every hand-written EVD row was an unschema'd structural
    operation (×415 legacy column-drift WARN baseline).  ``evidence-append``
    enforces the skeleton mechanically and stays OUT of content semantics
    (W-4): no keyword / whitelist / opinion scanning — the narrative is the
    caller's judgment (J10); only the mechanical skeleton is judged.
  * B-2 — decision rows had no writer at all (one truncation incident,
    FIX-312 exposure).  ``decision-append`` is the minimal governed append.

Contract consumption (M0 frozen revision ``m0-r1``, READ-ONLY — the change
rule in ``infra/fixtures/m0/manifest.json`` applies to any extension):

  * face 1  ``operation_id`` — ``new_operation_id`` / ``require_operation_id``
    / ``decide_operation_replay`` power the retry protocol;
  * face 3  ``ERROR_CODE_DISPOSITIONS`` — every refusal reports a closed
    error code + disposition class;
  * face 4  ``SchemaVersionWindow`` — rows carry ``schema v1``; unknown
    newer schemas are refused, never guessed;
  * face 5  ``WriterResult`` / ``EvidenceRef`` / ``EVIDENCE_REF_KINDS`` /
    ``REFERENCE_VALIDATION_STATES`` / ``IDEMPOTENCY_MODEL`` — structured
    results and the typed reference machine-check.
    ``reference_validation`` is deliberately SEPARATE from any verdict
    (arch round-2 §3): this CLI reports resolvability only; whether
    evidence is SUFFICIENT stays a human/LLM verdict and is never derived
    from file existence.

DoD ten items (0.86.0-architecture-evolution.md §4, items 0–9) mapping:

  0 model output untrusted — every string argument is type/shape checked;
    ``git_object`` values are form-validated before any subprocess; URL
    refs are syntax-checked and NEVER fetched (no network).
  1 pre-write full validation — the candidate row is fully built and
    validated (shape + IDs + refs + cross-record ID continuity) before the
    target is opened for writing.
  2 idempotency/conflict — same operation_id + same payload returns the
    recorded result (replay, never re-append); same id + different payload
    is refused (``operation_id_conflict``).  Idempotency is effect-based
    (查世界不信日志, ``IDEMPOTENCY_MODEL``): appends recover by locating the
    operation marker in the target file (world, not log); locks resume by
    comparing the world against the recorded target/baseline state.
  3 reliable persistence — explicit UTF-8 (no BOM), same-directory temp
    file + ``os.replace`` (atomic), original line endings and the original
    byte prefix preserved.
  4 post-write reread — the same validator re-parses the written row (no
    second schema definition) and the pre-write byte prefix is compared
    (a mismatch is disclosed, never auto-restored).
  5 dry-run + structured results — ``--dry-run`` renders the exact row and
    the full validation result while writing NOTHING; refusals carry the
    closed code + disposition (validation / conflict / retryable / manual).
  6 recovery — a crash between the target write and the ledger write is
    recovered by the effect-based replay above; locks operations record a
    pending-effects ledger entry (target + baseline) so a re-run either
    completes, re-applies from an unchanged baseline, or refuses as
    ``manual_intervention`` — never double-applies.
  7 guard tests — column-shape refusal / per-kind missing-ref refusal /
    same-op replay / concurrent appends (threading) / GBK + CJK payload /
    markdown pipe special characters / legacy ×415 rows untouched.
  8 progressive adoption — this module is opt-in: nothing in the engine
    routes through it, and the fallback is the pre-existing path (direct
    CLI / manual edit), not a schema relaxation.
  9 machine provenance — every machine-written row self-identifies
    (``机器写入：governance-store <command> <operation_id>`` marker in the
    basis cell; actor cell ``governance-store``).

Registration face (组合根装配 — wired by FEAT-055, 0.86.0 batch 2.0): the
four writer commands are now engine-dispatched (`registry._COMMANDS` +
verify_workflow main(); FEAT-020 frozen face re-baselined 88 → 95 keys in
the same change).  The module keeps its own composition root (``COMMANDS`` +
:func:`main`) so ``python governance_store.py <command> …`` keeps working —
both paths share one option fact source (``add_*_arguments``) and one
Namespace executor (``cmd_*``, FEAT-047 P2-1 caliber — no argv re-parse).

Batch-2.0 disclosure obligations discharged here (review-FEAT-046-CODE-R0
P3-2/P3-3, FEAT-055):

  * **Stale-lock takeover (P3-2; FIX-718)** — a lockfile is unlinked and
    taken over by the next acquirer when either (a) its recorded holder PID
    no longer exists on this machine (immediate crash recovery after a
    force-killed holder), or (b) its mtime is older than
    ``_LOCK_STALE_SECONDS`` (600s; a live holder that is pathologically slow
    or a PID reused by another process keeps the full 600s window).  The
    PID probe is read-only (``/proc`` on Linux, ``OpenProcess`` on Windows)
    and never signals the process.  The disclosed cost is a transient
    mutual-exclusion erosion (a stale holder that eventually finishes will
    not unlink its successor's lock — it no longer owns ``_acquired``).
  * **New .governance artifacts have no check coverage (P3-2)** —
    ``governance-store-ops.json`` (the operation ledger) and
    ``.governance-store-locks/`` (the lockfile dir) are read/written only by
    this module; no verify_workflow check guards them yet.  Unbounded ledger
    growth is registered as BT-4 (evolution §5); a structural check is a
    later-slice candidate, not silently assumed.
  * **governance_id matching is mention-level (P3-3)** —
    ``_validate_governance_id`` searches hot files and the archive with a
    ``\b``-delimited substring match, NOT row-anchored: a typo'd mention in
    prose is enough to report ``resolvable``.  Under the resolvability-only
    contract this cannot fabricate a verdict (validation ≠ sufficiency),
    and row-anchored matching is deferred deliberately — tightening it
    would change the resolvable face of existing legitimate references.

×415 legacy policy (arch round-2 §3): legacy rows are a legacy batch —
read-safety only; this writer constrains NEW rows and never rewrites or
re-judges existing content.

Zero injection surface: subprocess use is one argv-list ``git rev-parse
--verify`` on a form-validated value; no shell, no network, no templated
commands.  Cells containing a raw ``|`` or a newline are REFUSED (they
would change the column shape); the refusal message documents the two
safe spellings (inline-code span, full-width ｜).
New cells, their structured facts, lock reasons and added lock paths reject forbidden governance characters.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

from checks.evidence_domain import (  # noqa: E402
    EVIDENCE_ID_RE,
    evidence_writer_marker,
    read_structured_fact,
    requires_impact_evidence,
    structured_fact_result,
)
from contracts import (  # L0 — consumed read-only, never redefined  # noqa: E402
    ERROR_CODE_DISPOSITIONS,
    EVIDENCE_REF_KINDS,
    ContractViolation,
    EvidenceRef,
    IDEMPOTENCY_MODEL,
    REFERENCE_VALIDATION_STATES,
    RESULT_OK,
    SchemaVersionWindow,
    WriterResult,
    decide_operation_replay,
    new_operation_id,
    require_input_fingerprint,
    require_operation_id,
)
# FIX-379 item-2: the authoritative task-family vocabulary (single source;
# change_triage mirrors it verbatim — see the source's own comment).  The
# underscore name is imported deliberately: growing task_priority a public
# accessor is out of this ticket's file surface, and a third hand-copy of
# the list here would re-create the drift the alignment removes.
from task_priority import _TASK_FAMILY_PREFIXES as _TASK_FAMILY_PREFIXES_SOURCE  # noqa: E402
import evidence_body  # noqa: E402  (D11a external evidence body helper)

__all__ = [
    "COMMANDS",
    "DEC_COLUMNS",
    "DECISION_COLUMN_NAMES",
    "EVIDENCE_COLUMNS",
    "EVIDENCE_COLUMN_NAMES",
    "LEDGER_FILE_NAME",
    "SCHEMA_VERSION",
    "SCHEMA_WINDOW",
    "TargetLock",
    "atomic_write_bytes",
    "build_parser",
    "decision_append",
    "evidence_append",
    "lock_entry_expired",
    "locks_amend",
    "locks_extend",
    "locks_load",
    "locks_release",
    "main",
    "reclaimed_expired_lock_warning",
]


def __getattr__(name):
    """Keep explicit scanner imports compatible without loading them at startup."""
    if name in ("FORBIDDEN_CHARACTERS", "find_forbidden_characters"):
        import ledger_identifiers

        return getattr(ledger_identifiers, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ── constants ────────────────────────────────────────────────────────────────

GOVERNANCE_DIR_NAME = ".governance"
LOCKS_FILE_NAME = "agent-locks.json"
EVIDENCE_FILE_NAME = "evidence-log.md"
DECISION_FILE_NAME = "decision-log.md"
LEDGER_FILE_NAME = "governance-store-ops.json"
LOCK_DIR_NAME = ".governance-store-locks"
ARCHIVE_DIR_NAME = "archive"

SCHEMA_VERSION = 1
SCHEMA_WINDOW = SchemaVersionWindow(minimum=1, current=1)

#: The 10-column machine-row standard (DEC-168 row-family authority; the
#: TRIAGE family shape — id | task_ref | type | description | basis |
#: artifacts | actor | date | gate | conclusion).
EVIDENCE_COLUMNS = 10
EVIDENCE_COLUMN_NAMES = ("id", "task_ref", "type", "description", "basis", "artifacts",
                         "actor", "date", "gate", "conclusion")

#: The live decision-log row shape (DEC-147…DEC-221 hot-file convention):
#: 编号 | 日期 | 决策人 | 决策内容 | 依据.  The file's 11-column header is a
#: legacy projection; live hot rows are 5 cells and Check 13/14 do not read
#: decision rows by position — this writer follows the live shape.
DEC_COLUMNS = 5
DECISION_COLUMN_NAMES = ("编号", "日期", "决策人", "决策内容", "依据")

#: Mandatory non-empty decision cells: 编号 / 日期 / 决策人 / 决策内容.
DEC_MANDATORY_CELLS = 4

EVD_ROW_PREFIX = "EVD-"
DEC_ROW_PREFIX = "DEC-"

#: Engine-mirrored skeleton regexes (verify_workflow.py Check 16/18 caliber).
#: Mirrored verbatim so write-time validation and the post-write engine
#: checks agree — a row accepted here cannot add engine findings.
#: FIX-672 (REL-113 B4): the goal-alignment regex is a PUBLIC single source;
#: plan_impact.check_goal_alignment imports this exact object (function-level,
#: keeping the governance_store <- plan_impact import direction one-way).
GOAL_ALIGNMENT_RE = re.compile(
    r"目标对齐[:：]\s*(.+?)(?:\s*(?:用户影响[:：]|范围[:：]|依赖[:：]|架构影响[:：]|$))")
_FACT_BASIS_RE = re.compile(
    r"事实依据[:：]\s*(.+?)(?:\s*(?:目标对齐[:：]|用户影响[:：]|范围[:：]|依赖[:：]|架构影响[:：]|$))")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TASK_ID_RE = re.compile(r"^[A-Z]+-\d+\Z")


def is_task_id(value):
    """FIX-717 4.4 — the ONE task-id shape predicate (current PREFIX-NNN).

    FIX-726: ``fullmatch`` plus the ``\\Z`` anchor reject a trailing newline
    (``"FIX-1\\n"``); ``$`` with ``match`` accepted it, unlike the strict
    ``loop_workflow`` predicate this one replaced.
    """
    return bool(_TASK_ID_RE.fullmatch(str(value or "")))
_GIT_OBJECT_RE = re.compile(r"^[0-9a-f]{7,40}$|^HEAD(?:~[0-9]+)?$")

#: governance_id → the hot file (+ archive) whose rows carry that family.
#:
#: FIX-379 item-2 (0.86.0 M-2 量测边缘观察 #2) — vocabulary alignment to a
#: single source.  Two layers with different purposes used to drift apart:
#:   * TASK families (rows live in plan-tracker.md) — DERIVED from
#:     ``task_priority._TASK_FAMILY_PREFIXES`` (imported above), the
#:     authoritative task-family vocabulary that change_triage mirrors.
#:     Every triageable task id is therefore addressable as a
#:     ``governance_id`` evidence ref (mention-level search in
#:     plan-tracker.md), closing the "triage books the ticket but the ref
#:     machine-check rejects its family" gap for the 13 task prefixes the
#:     previous hand-copied map omitted (FMT/DIAG/MAINT/TD/DESIGN/
#:     CLEANUP/PRINCIPLE/TASK/RESEARCH/ACCEPT/INIT/PLAN/DOC).  Additive
#:     only: no previously resolvable ref changes meaning — a ref to an
#:     id genuinely absent from the tracker still reports unresolvable.
#:   * RECORD families (rows live in the other hot files) — kept
#:     explicit: these are record registries, not task ids, and are
#:     deliberately NOT part of the task-family vocabulary.
#: Ad-hoc prefixes outside BOTH layers are refused as unknown families UNLESS
#: the ID has a live task-table row (or a proven archived completion) — REL-108
#: §K2 rule one: the row wins over the prefix convention, and only an ID with
#: no row anywhere stays the honest unknown-family refusal.  The triage-side
#: entry gate is unchanged (shape-only ``PREFIX-NNN`` validation in
#: change_triage.py, both the triage-record and the agent-locks-acquire
#: paths).
_PLAN_TRACKER_ID_FAMILIES = {
    family: ("plan-tracker.md",)
    for family in sorted(_TASK_FAMILY_PREFIXES_SOURCE)
}
_RECORD_ID_FAMILIES = {
    "DEC": ("decision-log.md",),
    "EVD": ("evidence-log.md",),
    "RISK": ("risk-log.md",),
    "REVIEW": ("evidence-log.md",),
    "RECO": ("evidence-log.md",),
    "TRIAGE": ("evidence-log.md",),
}
_GOVERNANCE_ID_FAMILIES = {**_RECORD_ID_FAMILIES, **_PLAN_TRACKER_ID_FAMILIES}

#: REL-108 S8a — review receipt shape ``REVIEW-<task>-R<n>[-<slug>]``
#: (``review_record.py:1010-1013``). A receipt is resolved from the review id
#: in the ledger or from the receipt FILE — never from the task table.
_REVIEW_RECEIPT_RE = re.compile(
    r"^REVIEW-([A-Z]+-\d+)-R(\d+)(?:-([A-Za-z0-9][A-Za-z0-9._-]*))?$")

#: CLI aliases for the contract kinds (documented shorthand, normalized to
#: the frozen enum — the contract spelling is what gets stored).
_KIND_ALIASES = {
    "url_syntax": "url",
    "human_note": "human_observation",
}

_LOCK_STALE_SECONDS = 600
_LOCK_POLL_SECONDS = 0.05

_INPROC_GUARD = threading.Lock()
_INPROC_LOCKS: dict = {}


class StoreError(Exception):
    """Internal carrier for a structured writer refusal (never shown raw)."""

    def __init__(self, payload):
        super().__init__(payload.get("detail", "governance-store error"))
        self.payload = payload


# ── small fail-closed helpers ────────────────────────────────────────────────


def _require_text(where, value):
    if not isinstance(value, str) or not value.strip():
        raise StoreError({
            "code": "schema_violation",
            "detail": f"{where}: expected a non-empty string, got {value!r}",
        })
    return value


def _require_int(where, value, minimum=1):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise StoreError({
            "code": "schema_violation",
            "detail": f"{where}: expected an int >= {minimum}, got {value!r}",
        })
    return value


def _require_date(where, value):
    text = _require_text(where, value)
    if not _DATE_RE.match(text):
        raise StoreError({
            "code": "schema_violation",
            "detail": f"{where}: expected an ISO date YYYY-MM-DD, got "
                      f"{text!r}",
        })
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise StoreError({
            "code": "schema_violation",
            "detail": f"{where}: {text!r} is not a real calendar date",
        })
    return text


def _fingerprint(payload) -> str:
    """SHA-256 hex of the canonical normalized input (writer-stable)."""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _result_dict(result: WriterResult, **extra) -> dict:
    data = {
        "operation_id": result.operation_id,
        "code": result.code,
        "new_revision": result.new_revision,
        "observed_revision": result.observed_revision,
        "execution": result.execution,
        "detail": result.detail,
    }
    data.update(extra)
    return data


def _error_result(operation_id, code, detail, observed_revision=None) -> dict:
    """Build the structured refusal (closed code + disposition class)."""
    result = WriterResult(
        operation_id=operation_id,
        code=code,
        observed_revision=observed_revision,
        detail=detail,
    )
    return _result_dict(
        result,
        disposition=ERROR_CODE_DISPOSITIONS[code],
        error=True,
    )


def _ok_result(operation_id, new_revision, detail=None, **extra) -> dict:
    result = WriterResult(
        operation_id=operation_id,
        code=RESULT_OK,
        new_revision=new_revision,
        execution="succeeded",
        detail=detail,
    )
    return _result_dict(result, error=False, **extra)


def _refuse(payload):
    raise StoreError(payload)


def _returns_payload(fn):
    """Public API boundary: refusals come back as structured payload dicts
    (the acquire-pipeline convention — ``acquire_dispatch_locks`` never
    raises); internal helpers keep raising for control flow."""

    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except StoreError as exc:
            payload = exc.payload
            payload.setdefault("error", True)
            payload.setdefault(
                "disposition",
                ERROR_CODE_DISPOSITIONS.get(payload.get("code")))
            return payload

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


_ROOT_REMEDY = "从用户项目根运行，或传 --project-root <项目根>"
_MISSING_HOT_FILE_REMEDIES = {
    LOCKS_FILE_NAME: (
        "缺少 .governance/agent-locks.json。首次实际派工时由 agent-locks-acquire 创建锁表。"
        "若此前已有锁记录，请先从可核对的备份恢复。"
    ),
    EVIDENCE_FILE_NAME: (
        "缺少 .governance/evidence-log.md。已有证据记录请先从项目历史或备份恢复。"
        "首次接入可按 /governance 初始化规程，从 core/templates/evidence-log.md 补齐此文件。"
    ),
    DECISION_FILE_NAME: (
        "缺少 .governance/decision-log.md。已有决策记录请先从项目历史或备份恢复。"
        "首次接入可按 /governance 初始化规程，从 core/templates/decision-log.md 补齐此文件。"
    ),
}


def _root_hint(path: Path, *, check_missing=False):
    """Root-resolution note for a refusal about a governance hot file.

    REL-108 S11a: ``_read_bytes`` and ``_append_context`` receive only the
    path, and the writers' ``--project-root`` defaults to ``.`` — a refusal
    used to name a relative path with no way to tell which root it was
    resolved against.  The root is inferred from the ``<root>/.governance``
    shape; a path outside a ``.governance`` directory (library callers
    passing their own ``locks_path``) gets no note at all.
    """
    path = Path(path)
    if path.parent.name != GOVERNANCE_DIR_NAME:
        return None
    root = os.path.abspath(path.parent.parent)
    governance_dir = os.path.abspath(path.parent)
    cwd = os.path.abspath(os.getcwd())
    root_source = "cwd" if os.path.normcase(root) == os.path.normcase(cwd) \
        else "project_root"
    detail = (f" — 治理目录按当前目录（或按 --project-root）解析：{root}"
              f"（{governance_dir}）")
    try:
        from resolve_entry import PLUGIN_HOME  # the consumer-project misuse
        if Path.cwd().resolve().is_relative_to(Path(PLUGIN_HOME).resolve()):
            detail += "；当前目录是插件目录，不是项目根"
    except Exception:  # noqa: BLE001 — the hint never breaks the refusal
        pass
    remedy = _ROOT_REMEDY
    if check_missing and path.name in _MISSING_HOT_FILE_REMEDIES:
        # An existing entry may be unreadable or a link with no usable target.
        # Only an absent directory entry in an existing governance directory
        # needs recovery or initialization instructions.
        try:
            if path.parent.is_dir():
                try:
                    path.lstat()
                except FileNotFoundError:
                    remedy = _MISSING_HOT_FILE_REMEDIES[path.name]
        except OSError:
            pass
    detail += f"；补救：{remedy}"
    return {
        "detail": detail,
        "details": {"root": root, "root_source": root_source},
        "remedy": remedy,
    }


def root_hint_for_refusal(path, *, check_missing=False):
    """Return the root hint without obscuring the original refusal."""
    try:
        return _root_hint(path, check_missing=check_missing)
    except Exception:  # noqa: BLE001 — the hint never breaks the refusal
        return None


def _apply_root_hint(payload, path, *, check_missing=False):
    """Attach the root-resolution hint to a refusal payload, best effort.

    REL-108 S11a CR0-01/CR0-02: the hint must never break the refusal it
    annotates.  If it cannot be produced (``_root_hint`` returns ``None``,
    or raises — an unavailable cwd included), the original payload comes
    back unchanged: no ``details``, no ``remedy``, the old ``detail``.
    """
    hint = root_hint_for_refusal(path, check_missing=check_missing)
    if hint is None:
        return payload
    payload["detail"] += hint["detail"]
    payload["details"] = hint["details"]
    payload["remedy"] = hint["remedy"]
    return payload


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        payload = {
            "code": "manual_intervention",
            "detail": f"cannot read {path}: {exc}",
        }
        payload = _apply_root_hint(payload, path, check_missing=isinstance(exc, FileNotFoundError))
        _refuse(payload)


def _decode_utf8(path: Path, data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} is not valid UTF-8 ({exc}) — refusing to "
                      f"touch it (FIX-278: governance files are UTF-8; fix "
                      f"the file encoding first)",
        })


def _line_ending_of(data: bytes) -> str:
    return "\r\n" if data.endswith(b"\r\n") else "\n"


def _fsync_dir(path: Path) -> None:
    """Best-effort directory fsync after a replace (POSIX crash
    durability nicety; Windows disallows opening directories — swallowed).
    """
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Same-directory temp file + fsync + os.replace + dir fsync (DoD 3)."""
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


# FIX-709 G7: the atomic writer was consumed cross-module under the
# underscore name; ``atomic_write_bytes`` is now the public spelling and the
# old name stays a compatibility alias (no caller breaks).
_atomic_write_bytes = atomic_write_bytes


def _ledger_scan(line, *, expected_columns=None, ledger=None, source_cells=None):
    import governance_readers as readers

    scan = readers.scan_ledger_row(line)
    if expected_columns is not None and (len(scan.code_span_cells) != expected_columns or not scan.consistent):
        names = {"evidence": EVIDENCE_COLUMN_NAMES, "decision": DECISION_COLUMN_NAMES}.get(ledger)
        facts = readers.describe_row_disagreement(scan, column_names=names, expected_columns=expected_columns)
        tail_site = None
        earlier_fold = False
        if facts["category"] == "readback_to_border":
            # Earlier folded pipes may have closed, even when their openers
            # occupy every slot in the bounded list of diagnostic sites.
            tail = scan.unclosed[0]
            tail_site = readers._cell_location(scan, tail, names)
            earlier_fold = any(e.kind == "readback_swallows" and e.offset < tail for e in scan.events)
        if source_cells is not None:
            _locate_writer_separators(scan, facts, source_cells, names, readers._cell_location, tail_site)
        _refuse_row_shape(facts, ledger, tail_site=tail_site, earlier_fold=earlier_fold)
    return scan


def _split_row(line: str):
    return _ledger_scan(line).code_span_cells


def _render_row(cells) -> str:
    return "| " + " | ".join(cells) + " |"


def _normalize_path(path) -> str:
    return str(path or "").replace("\\", "/").strip()


# ── cross-process lock (stdlib, Windows + POSIX) ─────────────────────────────


def _inproc_mutex(key: str) -> threading.Lock:
    with _INPROC_GUARD:
        lock = _INPROC_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _INPROC_LOCKS[key] = lock
        return lock


_PROC_ROOT = "/proc"
_WINDOWS_PROCESS_API = None


def _windows_process_api():
    """Lazily resolve and cache kernel32 signatures for the PID probe."""
    global _WINDOWS_PROCESS_API
    if _WINDOWS_PROCESS_API is None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _WINDOWS_PROCESS_API = (ctypes, wintypes, kernel32)
    return _WINDOWS_PROCESS_API


def _windows_pid_exists(pid: int) -> bool:
    try:
        ctypes, wintypes, kernel32 = _windows_process_api()
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if handle:
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(
                        handle, ctypes.byref(exit_code)):
                    return True
                # A terminated process can still be opened while a handle
                # keeps its PID reserved; only STILL_ACTIVE (259) is live.
                return exit_code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        # ERROR_INVALID_PARAMETER (87) is the documented "no such process";
        # access denied (5) or any other error means the process still exists
        # or liveness is unknown — keep the 600s rule.
        return ctypes.get_last_error() != 87
    except Exception:
        return True


def _proc_pid_exists(pid: int) -> bool:
    try:
        os.stat("%s/%s" % (_PROC_ROOT.rstrip("/"), pid))
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError:
        # EACCES (hidepid), EIO and every other stat failure are not proof
        # of absence — keep the 600s rule.
        return True
    except Exception:
        return True
    return True


def _ps_pid_exists(pid: int) -> bool:
    try:
        probe = subprocess.run(
            ["ps", "-p", str(pid), "-o", "pid="],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return True
    try:
        if probe.returncode == 0:
            return True
        # ps exits 1 with empty output for "no matching process"; any other
        # non-zero result (or unexpected output) is an execution/probe
        # failure and stays fail-closed.
        if probe.returncode == 1 and not (probe.stdout or b"").strip():
            return False
    except Exception:
        return True
    return True


def _posix_pid_exists(pid: int) -> bool:
    try:
        proc_info = os.stat(_PROC_ROOT)
        proc_is_dir = stat.S_ISDIR(proc_info.st_mode)
    except FileNotFoundError:
        proc_is_dir = False
    except OSError:
        return True
    except Exception:
        return True
    if proc_is_dir:
        return _proc_pid_exists(pid)
    return _ps_pid_exists(pid)


def _pid_exists(pid: int) -> bool:
    """Read-only liveness probe for a local PID — never signals the process.

    Windows uses ``OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)``; Linux
    checks ``/proc/<pid>``; other POSIX hosts fall back to ``ps`` (no
    ``os.kill(pid, 0)``).  Only a clear "no such process" answer is False;
    permission, I/O, unknown and probe errors report True so the
    stale-takeover stays fail-closed (the 600s mtime rule still applies).
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_exists(pid)
    return _posix_pid_exists(pid)


class TargetLock:
    """O_EXCL lockfile + in-process mutex; contention is retryable.

    Lock order discipline: the record target first, then the ledger —
    every code path acquires them in that order, so nesting cannot
    deadlock.

    Stale-takeover semantics (P3-2 disclosure, batch-2.0 FEAT-055;
    FIX-718): a lockfile is unlinked by :meth:`_stale` and the acquire loop
    retries when its recorded holder PID no longer exists on this machine
    (immediate recovery after a force-killed holder) or when its mtime is
    older than ``_LOCK_STALE_SECONDS`` (600s).  A live PID — including one
    reused by another process — keeps the full 600s window.  The disclosed
    boundary (review-FEAT-046-CODE-R0 P3-2, verified): the takeover keys on
    the lockfile PATH, not on ownership — a slow holder A that resumes after
    its stale lock was taken over still holds ``_acquired=True``, so its
    ``__exit__`` will unlink the SUCCESSOR's active lockfile, opening a
    transient mutual-exclusion erosion window (a third acquirer can then
    create a fresh lock while the successor is still inside).  Unreachable
    by a healthy single-file atomic write (<600s); the takeover exists as
    crash recovery, not a scheduling feature, and fixing the ownership gap
    belongs to a lock-surface slice, not to wiring.
    """

    @staticmethod
    def path_for(target: Path) -> Path:
        return target.parent / LOCK_DIR_NAME / (target.name + ".lock")

    def __init__(self, target: Path, timeout_seconds: float = 10.0):
        self.path = self.path_for(target)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.timeout_seconds = timeout_seconds
        self._inproc = _inproc_mutex(str(self.path))
        self._acquired = False

    def __enter__(self):
        self._inproc.acquire()
        try:
            deadline = time.monotonic() + self.timeout_seconds
            while True:
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    if self._stale():
                        continue
                    if time.monotonic() >= deadline:
                        _refuse({
                            "code": "lock_contention",
                            "detail": f"target lock busy: {self.path} — retry "
                                      f"the same operation (transient, "
                                      f"disposition retryable)",
                        })
                    time.sleep(_LOCK_POLL_SECONDS)
                else:
                    self._acquired = True
                    break
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return self
        except BaseException:
            # A failed __enter__ does not get a matching __exit__.
            self.__exit__(None, None, None)
            raise

    def _owner_pid(self):
        """The holder PID written by :meth:`__enter__`, or None if unreadable.

        An empty/partial file (a concurrent holder between ``os.open`` and
        its PID write) or a non-numeric fixture falls back to the 600s rule.
        """
        try:
            raw = self.path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        if not raw.isdigit():
            return None
        pid = int(raw)
        return pid if pid > 0 else None

    def _stale(self) -> bool:
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return False
        if age <= _LOCK_STALE_SECONDS:
            holder_pid = self._owner_pid()
            if holder_pid is None or _pid_exists(holder_pid):
                return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def __exit__(self, *exc_info):
        if self._acquired:
            self._acquired = False
            try:
                self.path.unlink()
            except OSError:
                pass
        self._inproc.release()
        return False


# FIX-709 G7: the target-lock scaffold was consumed cross-module under the
# underscore name; ``TargetLock`` is now the public spelling and the old name
# stays a compatibility alias (no caller breaks).
_TargetLock = TargetLock


# ── operation ledger ─────────────────────────────────────────────────────────


def _ledger_path(governance_dir: Path) -> Path:
    return Path(governance_dir) / LEDGER_FILE_NAME


def _load_ledger(governance_dir: Path):
    path = _ledger_path(governance_dir)
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "operations": {}}
    try:
        loaded = json.loads(_decode_utf8(path, _read_bytes(path)))
    except ValueError as exc:
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} is not valid JSON ({exc}) — refusing to "
                      f"operate fail-closed; repair or remove the ledger",
        })
    if (not isinstance(loaded, dict)
            or not isinstance(loaded.get("operations"), dict)):
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} must be an object with an 'operations' "
                      f"object — refusing fail-closed",
        })
    for op_id, entry in loaded["operations"].items():
        if not isinstance(entry, dict) or entry.get("status") not in (
                "ok", "pending"):
            _refuse({
                "code": "manual_intervention",
                "detail": f"{path}: ledger entry {op_id!r} is malformed — "
                          f"refusing fail-closed",
            })
        try:
            require_input_fingerprint(
                f"{path}: entry {op_id!r}",
                entry.get("input_fingerprint"))
        except ContractViolation as exc:
            # A tampered/truncated fingerprint would make
            # decide_operation_replay treat the op as unseen ("execute")
            # and double-apply a locks mutation — fail closed instead.
            _refuse({
                "code": "manual_intervention",
                "detail": f"{path}: ledger entry {op_id!r} carries an "
                          f"invalid input_fingerprint ({exc}) — refusing "
                          f"fail-closed; repair or remove the ledger entry",
            })
    return loaded


def _ledger_transaction(governance_dir: Path, mutate, timeout_seconds=10.0):
    """Read-mutate-write the ledger under the ledger lock (lock order:
    callers already hold their record-target lock; ledger is innermost)."""
    with _TargetLock(_ledger_path(governance_dir), timeout_seconds):
        ledger = _load_ledger(governance_dir)
        result = mutate(ledger)
        _atomic_write_bytes(
            _ledger_path(governance_dir),
            (json.dumps(ledger, ensure_ascii=False, indent=2)
             + "\n").encode("utf-8"))
        return result


_REPLAY_SOURCES = {"ledger", "resume", "world_recovery"}


def _replay_payload(entry: dict, source="ledger") -> dict:
    stored = entry["result"]
    result = WriterResult(
        operation_id=stored["operation_id"],
        code=stored["code"],
        new_revision=stored.get("new_revision"),
        observed_revision=stored.get("observed_revision"),
        execution=stored.get("execution"),
        detail=stored.get("detail"),
    )
    return _result_dict(
        result,
        disposition=ERROR_CODE_DISPOSITIONS.get(result.code),
        error=result.code != RESULT_OK,
        replayed=source in _REPLAY_SOURCES,
        replay_source=source,
    )


def _ledger_entry(op_id, command, task_id, fingerprint, *, status, revision,
                  now, pending_effects=None, baseline_effects=None,
                  authority=None):
    timestamp = now.replace(microsecond=0).isoformat()
    entry = {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "task_id": task_id,
        "input_fingerprint": fingerprint,
        "status": status,
        "result": {"operation_id": op_id, "code": RESULT_OK,
                   "new_revision": revision, "observed_revision": None,
                   "execution": "succeeded" if status == "ok" else None,
                   "detail": None},
        "pending_effects": pending_effects,
        "baseline_effects": baseline_effects,
        "recorded_at": timestamp,
        "updated_at": timestamp,
    }
    if authority is not None:
        # FEAT-061 (C1-ARCH-01 epoch fencing audit face): decision-append
        # entries record the authority snapshot they committed under.
        # Additive — pre-FEAT-061 entries carry no field and every ledger
        # reader treats it as optional.
        entry["authority"] = authority
    return entry


# ── shared append pipeline (B-5 / B-2) ───────────────────────────────────────


def _append_context(governance_dir, repo_root, file_name):
    governance_dir = Path(governance_dir)
    target = governance_dir / file_name
    if not target.is_file():
        payload = {
            "code": "manual_intervention",
            "detail": f"{target} does not exist — governance hot files are "
                      f"created by governance init, never by an append",
        }
        payload = _apply_root_hint(payload, target, check_missing=True)
        _refuse(payload)
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    return governance_dir, target, root


def _scan_archive_ids(governance_dir: Path, prefix: str):
    """Collect ``PREFIX-<n>`` numbers from the archive tree (collision)."""
    numbers = set()
    archive = governance_dir / ARCHIVE_DIR_NAME
    if not archive.is_dir():
        return numbers
    pattern = re.compile(r"\b" + re.escape(prefix) + r"(\d+)\b")
    for path in archive.rglob("*.md"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        numbers.update(int(match) for match in pattern.findall(text))
    return numbers


def _archive_evidence_row_exists(governance_dir: Path, evd_id: str):
    """Row-anchored archive lookup (FIX-665 F15).

    Body prose that merely mentions ``| EVD-<n> |`` must not masquerade as an
    archived record; only a line whose KEY is the id counts. ``_scan_archive_ids``
    keeps its looser collision caliber and is not replaced by this helper.
    """
    archive = Path(governance_dir) / ARCHIVE_DIR_NAME
    if not archive.is_dir():
        return False
    pattern = re.compile(r"^\s*\|\s*" + re.escape(evd_id) + r"\s*\|", re.M)
    for path in archive.rglob("*.md"):
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if pattern.search(content):
            return True
    return False


def _impact_task_sets(governance_dir: Path):
    """``(active, completed)`` hot-task sets — the read-side predicate source.

    Same source as ``plan_impact.parse_impact_analysis_entries_with_exemptions``
    (FIX-371/DEC-227): ``current_release_task_ids | hot tracker statuses``
    split by the three-state completion read. A missing/unreadable plan
    tracker degrades to two empty sets (the read side then treats product rows
    as inactive and every task as non-exempt — never more strict than judge).
    """
    plan_path = Path(governance_dir) / "plan-tracker.md"
    if not plan_path.is_file():
        return frozenset(), frozenset()
    try:
        from governance_archive_data import expand_task_ids
        from plan_status import (_status_clean_cell,
                                 _status_is_writer_committed_cell)
        from plan_task_selection import (_current_release_task_ids,
                                         _hot_status_completion_state,
                                         _plan_hot_tracker_task_statuses)

        statuses = _plan_hot_tracker_task_statuses(plan_path=plan_path)
        release_ids = _current_release_task_ids(
            plan_path=plan_path, expand_task_ids=expand_task_ids)
        completed = {
            task_id for task_id, status in statuses.items()
            if _hot_status_completion_state(
                status, status_clean_cell=_status_clean_cell,
                status_is_writer_committed_cell=_status_is_writer_committed_cell)
        }
    except (OSError, ValueError, ImportError):
        return frozenset(), frozenset()
    hot = release_ids | set(statuses)
    return frozenset(hot - completed), frozenset(completed)


def _task_intersects(task_id, task_ids):
    """Read-side caliber: expand the cell's task ids and intersect."""
    from governance_archive_data import expand_task_ids
    return bool(expand_task_ids(task_id) & task_ids)


def _hot_id_numbers(text: str, prefix: str):
    """Row-anchored hot-file ID scan (markdown rows start with ``| ``)."""
    pattern = re.compile(r"^\s*\|?\s*" + re.escape(prefix) + r"(\d+)\b",
                         re.M)
    return [int(match) for match in pattern.findall(text)]


def _next_row_id(governance_dir: Path, text: str, prefix: str):
    """max(hot) + 1; refuse when the candidate number is already carried by
    a hot record row or by an archived record (Check 13 caliber: appending
    max+1 can only shrink existing gaps, never create one, and an id that
    already has a record is refused instead of duplicated).

    The hot side is judged ROW-ANCHORED, the same caliber as
    :func:`_hot_id_numbers`: only a line whose record key is ``PREFIX<n>``
    counts.  A mention of the next id inside another row's body (a forward
    reference) is prose, not a record — the SQLite unique-key caliber:
    uniqueness is judged on the row's key value, not on the characters
    present anywhere in the file.  The archive side keeps its
    word-boundary scan (archive files are prose-shaped, not row-shaped).

    Under a real scan the hot leg is unreachable: the candidate is
    max(hot)+1, so it can never already be a hot row number.  It is kept
    as an independent check that does not lean on the numbering arithmetic
    (the max() and the regex agreeing on the same row set), not as a
    reachable production path.
    """
    numbers = _hot_id_numbers(text, prefix)
    next_number = (max(numbers) + 1) if numbers else 1
    candidate = f"{prefix}{next_number}"
    candidate_row = re.compile(
        r"^\s*\|?\s*" + re.escape(candidate) + r"\b", re.M)
    if next_number in _scan_archive_ids(governance_dir, prefix) \
            or candidate_row.search(text) is not None:
        _refuse({
            "code": "cross_record_violation",
            "detail": f"next id {candidate} collides with an existing "
                      f"record (a hot record row or the archive) — ID "
                      f"continuity would break; resolve the collision "
                      f"manually",
        })
    return candidate


def _locate_writer_separators(scan, facts, source_cells, names, locate, tail_site):
    """Only the renderer knows which separators were inserted between its inputs."""
    # These ranges match _render_row's leading "| " and middle " | ".
    start = 2
    ranges = []
    for cell in source_cells:
        end = start + len(cell)
        ranges.append((start, end))
        start = end + 3
    boundaries = {end + 1 for _, end in ranges[:-1]}
    if facts["category"] == "shared_code_span":
        # Genuine inline spans may also contain pipes. Only spans swallowing
        # an actual argument boundary caused distinct inputs to merge.
        openers = {pipe.code_open for pipe in scan.both_hide if pipe.offset in boundaries}
        positions = openers | {scan.code_ends[p] for p in openers if p in scan.code_ends}
        if facts["border_swallowed"]:
            positions.add(scan.unclosed[0])
        facts["cells"] = [locate(scan, p, names) for p in sorted(positions)[:8]]

    # The scanner's indices and offsets describe its code-span reading. The
    # originating writer column may differ after an earlier split or merge.
    if names:
        sites = facts["cells"] if tail_site is None else [*facts["cells"], tail_site]
        for site in sites:
            start, end = scan.cell_ranges[site["index"] - 1]
            segment = scan.line[start:end]
            position = start + len(segment) - len(segment.lstrip()) + site["offset"]
            for name, (left, right) in zip(names, ranges):
                if left <= position < right:
                    site["column"] = name
                    break

    # A separator seen by both grammars in the middle of an input is a raw
    # pipe. It belongs to neither parsed cell, so locate it in the original
    # argument using the same code-point and context rules as the scanner.
    if len(facts["cells"]) < 8:
        hidden = {event.offset for event in scan.events if event.kind == "readback_swallows"}
        original = scan._replace(cell_ranges=ranges, code_span_cells=[cell.strip() for cell in source_cells])
        for _, position in scan.cell_ranges[:-1]:
            if position not in boundaries and position not in hidden:
                facts["cells"].append(locate(original, position, names))
                if len(facts["cells"]) == 8:
                    break


def _refuse_row_shape(facts, ledger, *, tail_site, earlier_fold):
    category = facts.pop("category")
    count, expected = facts["separator_count"], facts["expected_columns"]
    if count != expected:
        detail = (f"row has {count} columns, expected {expected} — a raw '|' outside an inline "
                  f"code span changes the shape; reword, use the full-width ｜, or wrap the segment in backticks")
    else:
        detail = f"row has {facts['readback_count']} columns on read-back, expected {expected} — the two readings disagree"
    if ledger is not None:
        facts["ledger"] = ledger
    sites = facts["cells"]
    where = ""
    first = tail_site or next(iter(sites), None)
    if first:
        column = f"（{first['column']}）" if "column" in first else ""
        where = f"第 {first['index']} 格{column}偏移 {first['offset']} 的 {first['char']}（{first['codepoint']}）"
    if category == "both_directions":
        cause = "两种读法不一致，两个方向各有分隔竖线被当作格内文字"
        if facts["shorter_view"] == "equal":
            cause += "，格数相同但文字不同"
        remedy = "改写带竖线的格，或把竖线改用全角 ｜"
    elif category == "readback_to_border":
        cause = f"{where} 落单，读回折格直至行尾"
        remedy = "补全配对的括号或引号；只把它包进反引号没有用"
        if earlier_fold:
            cause = f"先前已闭合的成对区段内有竖线，读回折格；{where} 落单，行尾边框竖线被并入末格"
            remedy = "把成对区段内的竖线写成全角 ｜；" + remedy
    elif category == "paired_readback":
        cause = "两种读法不一致，成对的引号或括号内有竖线"
        remedy = "把整段包进反引号，或把竖线改用全角 ｜"
    elif category == "code_span_hides":
        cause = "两种读法不一致，引号里的反引号使代码跨度吞入分隔竖线"
        remedy = "去掉或补配这个反引号，或把竖线改用全角 ｜"
    elif category == "shared_code_span":
        cause = "反引号的代码跨度把两种读法一起折格"
        if facts["border_swallowed"]:
            cause += "，落单的开字符吞入行尾边框竖线"
        remedy = "把反引号补配在同一格，或改用全角字符"
    elif category == "swallowed_border":
        cause = "两种读法不一致，行尾边框竖线被并入末格"
        remedy = "补全末格的配对，或改用全角字符"
        if count > expected or any(site["char"] == "|" for site in sites):
            cause += "，另有裸竖线"
            remedy += "；把裸竖线改写、写全角 ｜ 或包进反引号"
    elif category == "extra_columns":
        cause = f"裸竖线多分出格子：{where}" if where else "多出的分隔符可能是格内裸竖线，单凭行文本无法定位原入参"
        remedy = "改写裸竖线、写全角 ｜ 或包进反引号"
    else:
        cause = "格数少于期望"
        remedy = "补足缺的格"
    detail += f": {cause}"
    if where and where not in cause:
        detail += f"（{where}）"
    _refuse({"code": "schema_violation", "detail": detail, "cause": cause,
             "remedy": remedy, "details": facts})



def _validate_row_shape(row_text, *, expected_columns, mandatory, ledger=None, source_cells=None):
    """The ONE row validator — used pre-write and post-write (DoD 1/4)."""
    if "\n" in row_text.strip():
        _refuse({
            "code": "schema_violation",
            "detail": "rendered row spans multiple lines — a newline got "
                      "into a cell",
        })
    cells = _ledger_scan(row_text, expected_columns=expected_columns, ledger=ledger,
                         source_cells=source_cells).code_span_cells
    for index in range(mandatory):
        if not cells[index]:
            _refuse({
                "code": "schema_violation",
                "detail": f"mandatory cell {index + 1}/{expected_columns} "
                          f"is empty",
            })
    return cells


# The ledger and evidence readers split records at all these boundaries.
_LEDGER_LINE_BREAK = re.compile(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]")


def validate_machine_evidence_row(row_text, *, with_notes=False, source_cells=None):
    """Check a REVIEW or TRIAGE row before the writer begins its transaction."""
    from cli_diagnostics import Refusal

    expected = EVIDENCE_COLUMNS + int(with_notes)
    column_names = EVIDENCE_COLUMN_NAMES + ("unresolved_blockers",)
    row = row_text.removesuffix("\n")
    newline = _LEDGER_LINE_BREAK.search(row)
    if newline:
        index = next((i for i, cell in enumerate(source_cells or (), 1)
                      if _LEDGER_LINE_BREAK.search(cell)), None)
        if index is None:
            position = newline.start()
            scan = _ledger_scan(row)
            index = next((i for i, (start, end) in enumerate(scan.cell_ranges, 1)
                          if start <= position < end), None)
        column = column_names[index - 1] if index and index <= expected else None
        codepoint = f"U+{ord(newline.group()):04X}"
        detail = f"evidence row contains an embedded line break ({codepoint})"
        if column:
            detail = f"{detail} in column {index} ({column})"
        raise Refusal("command_refused", detail,
                      remedy="Keep all evidence fields on a single physical line.",
                      details={"column": column, "index": index, "codepoint": codepoint})

    try:
        cells = _validate_row_shape(row, expected_columns=expected, mandatory=expected,
                                    ledger="evidence", source_cells=source_cells)
    except StoreError as exc:
        payload = exc.payload
        if "details" in payload:
            raise Refusal("command_refused", payload["detail"], cause=payload.get("cause"),
                          remedy=payload.get("remedy"), details=payload["details"]) from exc
        cells = _ledger_scan(row).code_span_cells
        index = next(i for i, cell in enumerate(cells, 1) if not cell)
        column = column_names[index - 1]
        detail = f"evidence row column {index} ({column}) is empty"
        raise Refusal("command_refused", detail, remedy="Fill the required evidence field.",
                      details={"column": column, "index": index, "codepoint": None}) from exc

    # Both readers can agree on the same wrong cells if a delimiter spans
    # two writer fields and a literal pipe replaces the swallowed boundary.
    for index, (parsed, source) in enumerate(zip(cells, source_cells or ()), 1):
        if parsed != source.strip():
            column = column_names[index - 1]
            detail = f"evidence row readback crosses the original boundary of column {index} ({column})"
            raise Refusal("command_refused", detail,
                          remedy="Balance Markdown delimiters within each field and protect literal pipes.",
                          details={"column": column, "index": index, "codepoint": "U+007C",
                                   "category": "source_cell_mismatch"})


def _refuse_forbidden_characters(where, value):
    """Report up to twenty examples, retaining the full count for this source."""
    from ledger_identifiers import FORBIDDEN_CHARACTERS, find_forbidden_characters

    def strings(location, obj):
        if isinstance(obj, str):
            yield location, obj
        elif isinstance(obj, list):
            for index, item in enumerate(obj):
                yield from strings(f"{location}[{index}]", item)
        elif isinstance(obj, dict):
            # Number fields so an unsafe key cannot reach the diagnostic path.
            for index, (key, item) in enumerate(obj.items()):
                field = f"{location}[{index}]"
                yield from strings(field, key)
                yield from strings(field, item)

    count = 0
    occurrences = []
    for location, text in strings(where, value):
        for match in find_forbidden_characters(text):
            count += 1
            if count > 20:
                continue
            pos = match.start()
            cp = ord(match.group())
            if count == 1:
                if cp == 0xFEFF:
                    cause = "byte_order_mark"
                elif 0x202A <= cp <= 0x202E or 0x2066 <= cp <= 0x2069:
                    cause = "bidi"
                elif cp in (0x2028, 0x2029):
                    cause = "line_separator"
                else:
                    cause = "control"
            context = text[max(0, pos - 8):pos + 9]
            occurrences.append({
                "where": location,
                "line": 1 + text.count("\n", 0, pos),
                "col": pos - text.rfind("\n", 0, pos),
                "codepoint": f"U+{cp:04X}",
                "context": "".join(f"U+{ord(c):04X}" if ord(c) in FORBIDDEN_CHARACTERS else c
                                   for c in context),
            })
    if count:
        _refuse({"error": True, "code": "control_character", "disposition": "validation",
                 "detail": f"{where} contains forbidden governance characters",
                 "remedy": "路径用正斜杠；不要在内容里放转义序列",
                 "details": {"cause_key": cause, "occurrence_count": count, "occurrences": occurrences}})


def _cells_no_newline(where, cells):
    _validate_input_cells(where, cells, cells)


def _validate_input_cells(where, cells, raw_cells):
    for index, cell in enumerate(cells):
        if "\n" in cell or "\r" in raw_cells[index]:
            _refuse({
                "code": "schema_violation",
                "detail": f"{where}[{index}]: newline in cell — a row is a "
                          f"single line; reword the payload",
            })
    _refuse_forbidden_characters(where, raw_cells)
    for index, cell in enumerate(raw_cells):
        while cell:
            span, decoded, _ = read_structured_fact(cell)
            if span is None:
                break
            if decoded is not None:
                _refuse_forbidden_characters(f"{where}[{index}].json", decoded)
                cell = cell[span.stop:]
            elif cell.startswith("{", span.start):
                # A malformed object spans the entire remainder. Look past its opening brace.
                cell = cell[span.start + 1:]
            else:
                break


def _read_append_base(target, op_id, expected_revision, *, json_store=False):
    original = _read_bytes(target)
    if not original.strip():
        if json_store:
            detail = (f"{target} is empty — not a valid JSON store; refuse to append "
                      "(create it via the migration activation first)")
        else:
            detail = (f"{target} is empty — not a valid governance hot file; refuse to append "
                      "(create it via governance init first)")
        _refuse({"code": "schema_violation", "detail": detail})
    if expected_revision is not None and expected_revision != len(original):
        _refuse(_error_result(
            op_id, "revision_conflict",
            f"expected revision {expected_revision} != observed "
            f"{len(original)} — re-read the target and re-judge",
            observed_revision=len(original)))
    return original


def _validate_before_append(target, op_id, expected_revision, prepare_cells, *, dry_run=False, json_store=False):
    """Keep target errors ahead of input refusals without acquiring a writer lock."""
    try:
        return prepare_cells()
    except StoreError as exc:
        rejection = exc
    # A target failure must keep its original exception chain as well as its code.
    if dry_run:
        _decode_utf8(target, _read_bytes(target))
    else:
        original = _read_append_base(target, op_id, expected_revision, json_store=json_store)
        if json_store:
            from decision_repository import load_json_store

            load_json_store(target)
        else:
            _decode_utf8(target, original)
    raise rejection


def _post_write_append_check(target, original, row_text, op_id, marker,
                             validator, extra_rows=()):
    """DoD 4 — re-read; prefix comparison + SAME validator (no second schema).

    A prefix mismatch means a concurrent writer changed the file between our
    read and the replace — disclosed, never auto-restored (arch round-2 §5:
    恢复受版本检查保护).  ``extra_rows`` are the additional rows of the same
    write (FIX-690 §3.8: the parking row rides along); each is checked and
    validated like the primary row.
    """
    current = _read_bytes(target)
    if not current.startswith(original):
        _refuse({
            "code": "manual_intervention",
            "detail": f"post-write reread: {target} byte prefix changed "
                      f"(concurrent write?) — DISCLOSING, not restoring; "
                      f"verify the file before further writes "
                      f"(operation {op_id})",
        })
    text = _decode_utf8(target, current)
    if marker not in text:
        _refuse({
            "code": "manual_intervention",
            "detail": f"post-write reread: appended row (operation "
                      f"{op_id}) not found in {target}",
        })
    appended_lines = [row_text.strip()]
    appended_lines.extend(str(row).strip() for row in extra_rows)
    for appended_line in appended_lines:
        if appended_line not in text:
            _refuse({
                "code": "manual_intervention",
                "detail": f"post-write reread: row text mismatch in {target}",
            })
        validator(appended_line, op_id)


def _append_row_bytes(original: bytes, row_text: str) -> bytes:
    return _append_rows_bytes(original, [row_text])


def _append_rows_bytes(original: bytes, row_texts):
    """Append one or more rendered rows in ONE write, keeping the ending."""
    ending = _line_ending_of(original)
    prefix_newline = b"" if original.endswith(b"\n") else b"\n"
    chunk = b"".join((row_text + ending).encode("utf-8")
                     for row_text in row_texts)
    return original + prefix_newline + chunk


def _dry_run_append(target, row_builder, *, validator, op_id,
                    fingerprint, checked_refs):
    """DoD 5 — full parse + validation, ZERO writes (no lock, no ledger).

    The rows are built through the SAME collision-checked id assignment as
    a real write (``row_builder`` calls ``_next_row_id``), so a dry-run
    PASS predicts the real write on the id-continuity leg too (P2-1).  A
    builder may return one row or a list (FIX-690 §3.8's two-row write);
    every row is validated.
    """
    text = _decode_utf8(target, _read_bytes(target))
    built = row_builder(text)
    rows = list(built) if isinstance(built, (list, tuple)) else [built]
    for row_text in rows:
        validator(row_text, op_id)
    return {
        "dry_run": True,
        "operation_id": op_id,
        "input_fingerprint": fingerprint,
        "next_id": _split_row(rows[0])[0],
        "row": rows[0],
        "rows": rows,
        "refs": checked_refs,
        "target": str(target),
        "bytes_written": 0,
        "code": RESULT_OK,
        "error": False,
    }


# ── typed reference machine-check (arch round-2 §3) ──────────────────────────


def _parse_refs(raw) -> list:
    """Parse typed references (CLI aliases normalized to contract kinds)."""
    from cli_diagnostics import split_ref_argument
    if raw in (None, ""):
        return []
    if not isinstance(raw, (list, tuple)):
        _refuse({
            "code": "schema_violation",
            "detail": "--refs must be a list of kind:value strings",
        })
    refs = []
    for index, item in enumerate(raw):
        text = _require_text(f"--refs[{index}]", item)
        kind, value = split_ref_argument(text)
        if not value:
            _refuse({
                "code": "schema_violation",
                "detail": f"--refs[{index}]: expected kind:value, got "
                          f"{text!r}",
            })
        kind = _KIND_ALIASES.get(kind.strip(), kind.strip())
        try:
            refs.append(EvidenceRef(kind=kind, value=value.strip()))
        except ContractViolation as exc:
            _refuse({
                "code": "schema_violation",
                "detail": f"--refs[{index}]: contract violation — {exc}",
            })
    return refs


def _validate_ref(ref: EvidenceRef, repo_root: Path, governance_dir: Path, *, archive_read_errors=None):
    """Machine-check one typed reference → (state, detail).

    Resolvability ONLY (never a sufficiency verdict); URL refs are never
    fetched; ``git_object`` is form-checked before any subprocess and the
    subprocess is one argv-list git rev-parse (no shell).
    """
    kind, value = ref.kind, ref.value
    if kind == "repo_file":
        # P3-4 (review-FEAT-046-CODE-R0; batch-2.0 read-side tightening,
        # FEAT-055): the value must resolve INSIDE the repo root — an
        # absolute path or a ``..``-prefixed escape used to pass a bare
        # existence test against anything the process can see.  Still a
        # read-only check (``is_file``); an escaping path now reports
        # unresolvable, which the caller refuses on (cross_record_violation).
        candidate = repo_root / value.replace("\\", "/")
        try:
            resolved = candidate.resolve()
            inside = resolved.is_relative_to(Path(repo_root).resolve())
        except (ValueError, OSError):
            inside = False
        if not inside:
            return ("unresolvable",
                    f"path escapes the repo root: {value}")
        if resolved.is_file():
            return "resolvable", "path exists"
        return "unresolvable", f"path does not exist: {value}"
    if kind == "git_object":
        if not _GIT_OBJECT_RE.match(value):
            return ("unresolvable",
                    "expected 7-40 hex chars or HEAD/~N form")
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "--quiet",
                 "--verify", value],
                capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return ("not_yet_verifiable",
                    "git unavailable — resolvability not decided")
        if proc.returncode == 0:
            return "resolvable", "object parses"
        return "unresolvable", "git rev-parse could not verify the object"
    if kind == "governance_id":
        return _validate_governance_id(value, governance_dir, archive_read_errors=archive_read_errors)
    if kind == "url":
        parts = urllib.parse.urlsplit(value)
        if (parts.scheme in ("http", "https") and parts.netloc
                and all(ch.isprintable() and not ch.isspace()
                        for ch in value)):
            return ("resolvable",
                    "URL syntax valid (not fetched — no network by design)")
        return "unresolvable", "URL must be an absolute http(s) URL"
    if kind == "human_observation":
        # Content non-empty is the only mechanical face (already enforced by
        # EvidenceRef); the state is machine-stamped not_yet_verifiable so
        # the row cannot pretend a machine verification happened.
        return ("not_yet_verifiable",
                "human observation — machine-unchecked by design")
    _refuse({
        "code": "schema_violation",
        "detail": f"unknown evidence reference kind {kind!r} "
                  f"(closed enum {EVIDENCE_REF_KINDS})",
    })


def _known_task_ids(governance_dir: Path, *, archive_read_errors=None) -> frozenset:
    """REL-108 §K2 rule one input: live task rows ∪ archive-completed IDs.

    The live face reads through the single parse source
    (``task_priority.parse_task_dependencies``); the archived face uses both
    existing archive readers. A read failure degrades to the empty set — the
    caller then reports the honest "unknown family" refusal (never raises).
    """
    from governance_archive_data import load_completed_task_index, load_completed_task_rows

    ids = set()
    plan = Path(governance_dir) / "plan-tracker.md"
    try:
        from task_priority import parse_task_dependencies
        if plan.is_file():
            ids.update(
                task.task_id
                for task in parse_task_dependencies(
                    plan.read_text(encoding="utf-8")))
        ids.update(load_completed_task_index(governance_dir, archive_read_errors=archive_read_errors))
    except (OSError, ValueError, ImportError):
        pass  # Preserve the existing hot-table failure and its effect on this branch.
    ids.update(load_completed_task_rows(governance_dir, archive_read_errors=archive_read_errors))
    return frozenset(ids)


def _resolve_review_receipt(value, match, governance_dir: Path):
    """Resolve ``REVIEW-<task>-R<n>[-<slug>]`` → (state, detail).

    Two faces, neither of them the task table: the receipt FILE
    (``review-<task>-R<n>[-<slug>].md`` beside the hot ledger) and the review
    id recorded in the ledger (mention caliber, same as every other
    governance_id row).
    """
    task_id, round_n, slug = match.group(1), match.group(2), match.group(3)
    names = ["review-{0}-R{1}.md".format(task_id, round_n)]
    if slug:
        names.append("review-{0}-R{1}-{2}.md".format(task_id, round_n, slug.lower()))
        names.append("review-{0}-R{1}-{2}.md".format(task_id, round_n, slug.upper()))
    for name in names:
        if (Path(governance_dir) / name).is_file():
            return "resolvable", f"found review receipt file {name}"
    pattern = re.compile(r"\b" + re.escape(value) + r"\b")
    for name in _GOVERNANCE_ID_FAMILIES.get("REVIEW", ("evidence-log.md",)):
        path = Path(governance_dir) / name
        if path.is_file() and pattern.search(
                _decode_utf8(path, _read_bytes(path))):
            return "resolvable", f"found in {name}"
    archive = Path(governance_dir) / ARCHIVE_DIR_NAME
    if archive.is_dir():
        for path in archive.rglob("*.md"):
            try:
                if pattern.search(path.read_text(
                        encoding="utf-8", errors="replace")):
                    return "resolvable", f"found in archive: {path.name}"
            except OSError:
                continue
    return ("unresolvable",
            f"{value} not found in the review receipts or the review ledger")


def _validate_governance_id(value, governance_dir: Path, *, archive_read_errors=None):
    """Mention-level hot+archive search → (state, detail).

    P3-3 disclosure (batch-2.0 FEAT-055): the match is a ``\\b``-delimited
    substring search over whole files, NOT row-anchored — a mention in prose
    is enough to report ``resolvable`` (asymmetric with the row-anchored
    ``_hot_id_numbers`` used for ID allocation).  Under the
    resolvability-only contract this cannot fabricate a sufficiency verdict;
    row-anchored tightening would change the resolvable face of existing
    legitimate references and is therefore deferred deliberately.

    REL-108 S8a (design K2 rule one) adds two identity faces, both still
    resolvability-only:

      - a review receipt ``REVIEW-<task>-R<n>[-<slug>]`` resolves from its
        receipt file or its ledger row (:func:`_resolve_review_receipt`);
      - an UNREGISTERED prefix resolves when the id is a live task row (or a
        proven archived completion) — the row beats the prefix convention;
        with no row it stays the honest unknown-family refusal.
    """
    match = re.match(r"^([A-Z]+)-(\d+)$", value)
    if match is None:
        receipt = _REVIEW_RECEIPT_RE.match(value)
        if receipt is not None:
            return _resolve_review_receipt(value, receipt, governance_dir)
        return "unresolvable", "expected FAMILY-NUMBER form (e.g. DEC-221)"
    family = match.group(1)
    files = _GOVERNANCE_ID_FAMILIES.get(family)
    if files is None:
        if value in _known_task_ids(governance_dir, archive_read_errors=archive_read_errors):
            return ("resolvable",
                    f"{value} is a task row in plan-tracker.md or its archive")
        return ("unresolvable",
                f"unknown governance id family {family!r} "
                f"(known: {sorted(_GOVERNANCE_ID_FAMILIES)})")
    pattern = re.compile(r"\b" + re.escape(value) + r"\b")
    for name in files:
        path = governance_dir / name
        if path.is_file() and pattern.search(
                _decode_utf8(path, _read_bytes(path))):
            return "resolvable", f"found in {name}"
    archive = governance_dir / ARCHIVE_DIR_NAME
    if archive.is_dir():
        for path in archive.rglob("*.md"):
            try:
                if pattern.search(path.read_text(
                        encoding="utf-8", errors="replace")):
                    return "resolvable", f"found in archive: {path.name}"
            except OSError:
                continue
    return "unresolvable", f"{value} not found in {files} or archive"


def _validate_refs(refs, repo_root, governance_dir):
    checked = []
    for ref in refs:
        archive_read_errors = []
        if ref.kind == "governance_id":
            state, detail = _validate_ref(ref, repo_root, governance_dir, archive_read_errors=archive_read_errors)
        else:
            state, detail = _validate_ref(ref, repo_root, governance_dir)
        if state not in REFERENCE_VALIDATION_STATES:
            _refuse({
                "code": "schema_violation",
                "detail": f"reference validation state {state!r} is outside "
                          f"the frozen three-state enum "
                          f"{REFERENCE_VALIDATION_STATES} — contract drift",
            })
        if state == "unresolvable":
            refusal = {
                "code": "cross_record_violation",
                "detail": f"reference {ref.kind}:{ref.value} is "
                          f"unresolvable ({detail}) — fix or drop the ref "
                          f"(per-kind refusal: machine-checkable kinds must "
                          f"resolve; url is syntax-only; human observation "
                          f"is never machine-refused)",
            }
            if archive_read_errors:
                refusal["details"] = {"archive_read_errors": archive_read_errors}
            _refuse(refusal)
        checked.append({"kind": ref.kind, "value": ref.value,
                        "validation": state, "detail": detail})
    return checked


# ── evidence-append (B-5) ────────────────────────────────────────────────────

#: FIX-690 §3.8: the task-level review line's evidence row types. The same
#: closed vocabulary as ``goal_bridge.TASK_LINE_PATH_TYPE`` /
#: ``TASK_LINE_PARKED_TYPE`` (the reader is the bridge; a regression test
#: pins the two definitions equal).
PATH_SWITCH_EVD_TYPE = "换路径"
PATH_SWITCH_PARKED_EVD_TYPE = "换路径-停放"
PATH_SWITCH_PARKING_ARTIFACTS = "evidence-log.md"


def _evidence_artifacts(artifacts, refs):
    refs_cell = artifacts
    if refs:
        rendered = "; ".join(
            f"refs[{item['kind']}:{item['value']}={item['validation']}]"
            for item in refs)
        refs_cell = f"{artifacts}；{rendered}" if artifacts else rendered
    return refs_cell


def _evidence_cells(*, evd_id, task_id, evd_type, description, basis,
                    artifacts, actor, date_str, gate, conclusion, refs, op_id,
                    corrects=None):
    marker = evidence_writer_marker(op_id, schema_version=SCHEMA_VERSION,
                                    corrects=corrects)
    basis_cell = f"事实依据：{basis} {marker}".strip()
    refs_cell = _evidence_artifacts(artifacts, refs)
    return [evd_id, task_id, evd_type, description, basis_cell, refs_cell,
            actor, date_str, gate, conclusion]


def _render_evidence_row(cells):
    row_text = _render_row(cells)
    _validate_row_shape(row_text, expected_columns=EVIDENCE_COLUMNS,
                        mandatory=EVIDENCE_COLUMNS, ledger="evidence", source_cells=cells)
    return row_text


def _build_evidence_row(*, evd_id, task_id, evd_type, description, basis,
                        artifacts, actor, date_str, gate, conclusion, refs,
                        op_id, corrects=None):
    cells = _evidence_cells(evd_id=evd_id, task_id=task_id, evd_type=evd_type, description=description,
                            basis=basis, artifacts=artifacts, actor=actor, date_str=date_str, gate=gate,
                            conclusion=conclusion, refs=refs, op_id=op_id,
                            corrects=corrects)
    _cells_no_newline("evidence cell", cells)
    return _render_evidence_row(cells), cells


def _validate_evidence_content(cells):
    """Skeleton-only content checks (W-4: NO semantic scanning beyond the
    mirrored engine rules — Check 16 skeleton pair + the B4-1 Check 17
    intake mirror)."""
    goal = GOAL_ALIGNMENT_RE.search(cells[3])
    if goal is None:
        _refuse({
            "code": "schema_violation",
            "detail": "description lacks a 目标对齐： field (Check 16 "
                      "skeleton) — the goal-alignment passage is part of "
                      "the mandatory row skeleton",
        })
    goal_text = goal.group(1).strip()
    if len(goal_text) < 30:
        _refuse({
            "code": "schema_violation",
            "detail": f"目标对齐 passage is {len(goal_text)} chars, "
                      f"needs >= 30 (Check 16 mirrored rule)",
        })
    basis_payload = _FACT_BASIS_RE.search(cells[4])
    if basis_payload is None or not basis_payload.group(1).strip():
        _refuse({
            "code": "schema_violation",
            "detail": "basis cell must carry a non-empty 事实依据： payload",
        })
    _validate_user_impact_passage(cells[3])


# B4-1 (FIX-405 batch) / FIX-406 F-2: the Check 17 intake mirror — a
# description that CARRIES a 用户影响： passage must already satisfy the
# four-subfield shape (获得=/感知=/体验变化=/迁移指南=), the 获得= closed
# vocabulary, and the rule-5 breaking-change mirror (体验变化=是 with
# 迁移指南=不需要) at APPEND time. Coverage statement (FIX-406 F-2
# narrowed): rules 1-4's intake-judgeable faces (missing subfields /
# out-of-enum 获得 / breaking-change-without-migration) can no longer be
# WRITTEN through this writer — the EVD-1252 class is closed at intake.
# Check 17's rule 6 (migration-guide PATH existence) depends on repo
# state at read time and stays with the engine check as the final gate;
# rows without the passage keep the pre-existing skeleton contract.
#
# FIX-406 F-2 predicate unification: the subfield regexes, the closed
# vocabulary, and the passage terminator live HERE as the single
# definition — the engine's Check 17 imports these constants (one
# definition, two consumers; the writer domain owns the intake shape).
#
# FIX-668 (REL-113 B4): ONE four-subfield parser for both faces. The pre-fix
# write-side regexes stopped only at commas/semicolons, so a
# space-separated legacy row (「体验变化=是 迁移指南=不需要」) made the value
# swallow the next label. The lookahead on the NEXT KNOWN SUBFIELD NAME keeps
# that legacy row readable without weakening the separator set (， , ; ；).
# ``parse_user_impact_subscores`` is the single consumer entry point;
# plan_impact.judge_user_impact_row imports it function-level (same
# one-way import direction as VALID_OBTAIN_VALUES).
_USER_IMPACT_PASSAGE_RE = re.compile(
    r"用户影响[:：](.+?)(?:目标对齐[:：]|范围[:：]|依赖[:：]|架构影响[:：]|$)",
    re.S)
VALID_OBTAIN_VALUES = (
    "plugin update", "governance-init", "governance-update",
    "手动", "自动生效（下次会话）", "自动生效", "不需要",
)
_USER_IMPACT_LABELS = ("获得", "感知", "体验变化", "迁移指南")
USER_IMPACT_SUBFIELD_RES = tuple(
    (label + "=", re.compile(
        re.escape(label) + r"\s*=\s*([^,，;；]*?)\s*"
        r"(?=[,，;；]|(?:获得|感知|体验变化|迁移指南)\s*=|$)"))
    for label in _USER_IMPACT_LABELS
)


def parse_user_impact_subscores(text):
    """Parse the four 用户影响 sub-fields out of a passage (shared by both
    the writer intake and ``plan_impact.judge_user_impact_row``).

    Trailing sentence punctuation rides the LAST sub-field's value (the
    passage ends with 「…迁移指南=不需要。」) — stripped here so both faces
    compare the same strings. Missing sub-fields are simply absent from the
    returned dict; each caller keeps its own missing-field judgment.
    """
    values = {}
    for label, pattern in USER_IMPACT_SUBFIELD_RES:
        match = pattern.search(text or "")
        if match is not None:
            values[label] = match.group(1).strip().rstrip("。.，,；;、 ")
    return values


def _validate_user_impact_passage(description):
    """Check 17 mirrored at intake: refuse a malformed 用户影响 passage."""
    passage = _USER_IMPACT_PASSAGE_RE.search(description)
    if passage is None:
        return
    text = passage.group(1).strip()
    values = parse_user_impact_subscores(text)
    missing = [label for label, _ in USER_IMPACT_SUBFIELD_RES
               if not values.get(label)]
    if missing:
        _refuse({
            "code": "schema_violation",
            "detail": "用户影响 passage lacks sub-field(s): "
                      f"{', '.join(missing)} (Check 17 mirrored at intake — "
                      "拒坏格式于 append 时，不再产生事后红灯)",
        })
    obtain_value = values.get("获得=")
    if obtain_value is not None and obtain_value not in VALID_OBTAIN_VALUES:
        _refuse({
            "code": "schema_violation",
            "detail": f"获得= 值 {obtain_value!r} 不在合法枚举 "
                      f"({', '.join(VALID_OBTAIN_VALUES)}) — Check 17 "
                      "mirrored at intake",
        })
    # FIX-406 F-2: rule-5 BLOCKING mirror — a breaking user-visible change
    # (体验变化=是) with no migration guide (迁移指南=不需要) is refused.
    if (values.get("体验变化=") == "是"
            and values.get("迁移指南=") == "不需要"):
        _refuse({
            "code": "schema_violation",
            "detail": "用户影响 passage: 体验变化=是（破坏性变更）搭配 "
                      "迁移指南=不需要 — 破坏性变更 MUST 携带迁移指南"
                      "（Check 17 rule-5 BLOCKING mirrored at intake）",
        })


_REVIEW_RECORD_EXAMPLE = "--review-record REVIEW-FIX-301-R0"
_REVIEW_COMMANDS_EXAMPLE = ('结构化事实：{"commands":[{"cmd":"python --version","exit_code":0,'
                            '"summary":"Interpreter version was printed"}]}')


def _locate_review_object(description, basis):
    """Return the replaceable commands object or the strict input error for a new receipt."""
    inputs = []
    for index, cell in enumerate((description, basis)):
        span, supplied, error = read_structured_fact(cell)
        if span is None:
            continue
        if error:
            return None, error
        if read_structured_fact(cell[span.stop:])[0] is not None:
            return None, "multiple 结构化事实 fields are ambiguous"
        inputs.append((index, span, supplied))
    if len(inputs) != 1:
        return None, ("--review-record requires one 结构化事实 JSON object containing commands "
                      f"in --basis or --description, for example {_REVIEW_COMMANDS_EXAMPLE}")
    index, span, supplied = inputs[0]
    if not isinstance(supplied, dict) or set(supplied) != {"commands"}:
        return None, ("only commands may be supplied with --review-record; "
                      "the review and Git facts come from the referenced records. "
                      f"Place {_REVIEW_COMMANDS_EXAMPLE} in --basis or --description")
    return (index, span, supplied), None


def _review_evidence(description, basis, root, task_id, review_records, review_base, review_commit,
                     fingerprint, review_object):
    from review_record import derive_review_facts

    if any(str(review_id).lstrip().startswith(("{", "[")) for review_id in review_records):
        _refuse({"code": "schema_violation", "detail":
                 f"Pass one formal review ID per --review-record, for example {_REVIEW_RECORD_EXAMPLE}. "
                 f"Put command evidence in --basis or --description as {_REVIEW_COMMANDS_EXAMPLE}"})
    match, error = review_object
    if error:
        _refuse({"code": "schema_violation", "detail": error})
    index, span, supplied = match
    try:
        facts = derive_review_facts(root, task_id, review_records, base=review_base, commit=review_commit)
    except (ValueError, OSError) as exc:
        _refuse({"code": "schema_violation", "detail": str(exc)})
    facts["commands"] = supplied["commands"]
    # The ledger may be lost after the row was persisted. Bind the original request
    # so recovery can distinguish a retry from a different use of the same op id.
    facts["review"]["input_fingerprint"] = fingerprint
    encoded = json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
    # Keep arbitrary Git paths and shell commands inside a single Markdown cell.
    encoded = encoded.replace("|", r"\u007c").replace("`", r"\u0060")
    cells = [description, basis]
    cells[index] = cells[index][:span.start] + encoded + cells[index][span.stop:]
    return cells


def _validate_declared_evidence(description, basis):
    _, _, issues = structured_fact_result(description, basis, machine_attested=True)
    if issues:
        _refuse({"code": "schema_violation", "detail": "；".join(issues)})


def _has_user_impact_passage(description):
    """A non-empty 用户影响： passage (the Check 17 rule-1 selection face)."""
    passage = _USER_IMPACT_PASSAGE_RE.search(description)
    return passage is not None and bool(passage.group(1).strip())


def _evidence_row_validator(row_text, op_id, *, active_task_ids=None,
                            completed_task_ids=None):
    cells = _validate_row_shape(row_text, expected_columns=EVIDENCE_COLUMNS,
                                mandatory=EVIDENCE_COLUMNS, ledger="evidence")
    _validate_evidence_content(cells)
    # FIX-665 F6/F18: the write side uses the READ side's active predicate —
    # hot task ids minus completed tasks. ``active_task_ids=None`` keeps the
    # legacy active=True semantics for direct callers/tests.
    active = True if active_task_ids is None \
        else _task_intersects(cells[1], active_task_ids)
    exempt = (False if completed_task_ids is None
              else _task_intersects(cells[1], completed_task_ids))
    if requires_impact_evidence(cells[1], cells[2], cells[5],
                                active=active) and not exempt:
        if not _has_user_impact_passage(cells[3]):
            _refuse({
                "code": "schema_violation",
                "detail": "被检查 17 判定的证据行必须在 --description 携带 "
                          "用户影响： 段落与四个子字段（获得=、感知=、"
                          "体验变化=、迁移指南=）；若补正账本里已有的缺字段"
                          "行，请另用 --corrects <EVD 编号> 追加更正记录，"
                          "不要改写原行",
            })
        _validate_declared_evidence(cells[3], cells[4])
    if f"evidence-append {op_id}" not in row_text:
        _refuse({
            "code": "manual_intervention",
            "detail": "row lost its machine provenance marker",
        })


def _evidence_row_validator_for(active_task_ids, completed_task_ids):
    """One validator OBJECT per append (FIX-665 F19).

    The pre-write check, the post-write reread and --dry-run all receive this
    exact object, so the active/completed judgment sets cannot drift between
    them.
    """
    def validate(row_text, op_id):
        return _evidence_row_validator(
            row_text, op_id, active_task_ids=active_task_ids,
            completed_task_ids=completed_task_ids)
    return validate


def _validate_correction_target(text, corrects_id, task_id, root,
                                active_task_ids, completed_task_ids,
                                governance_dir):
    """Refuse an invalid --corrects target BEFORE any byte is written.

    Shared by the real write path and ``build(text)`` (dry-run). Rejection
    table (design v2 1.4/6.4): target missing / archived / duplicated /
    not a 10-column machine row / cross-task / not selected by Check 17 /
    not currently FAILing a missing user-impact passage.
    """
    from plan_impact import judge_user_impact_row

    pattern = re.compile(r"^\s*\|\s*" + re.escape(corrects_id) + r"\s*\|")
    matches = [line.strip() for line in text.split("\n")
               if pattern.match(line)]
    if not matches:
        if _archive_evidence_row_exists(governance_dir, corrects_id):
            _refuse({
                "code": "cross_record_violation",
                "detail": f"目标 {corrects_id} 已归档；检查 17 只读主账热行，"
                          f"归档行不需要也不接受更正",
            })
        _refuse({
            "code": "cross_record_violation",
            "detail": f"主账行 {corrects_id} 不存在；先用 check-user-impact "
                      f"或账本核对编号",
        })
    if len(matches) > 1:
        _refuse({
            "code": "cross_record_violation",
            "detail": f"目标 {corrects_id} 在主账出现 {len(matches)} 次，"
                      f"无法确定更正对象；先核对并消除重复行",
        })
    target_cells = _split_row(matches[0])
    if len(target_cells) != EVIDENCE_COLUMNS:
        _refuse({
            "code": "cross_record_violation",
            "detail": f"目标行 {corrects_id} 不是当前 10 列机器布局"
                      f"（{len(target_cells)} 列），无法按检查 17 的列位判断；"
                      f"--corrects 只支持 10 列主账机器行",
        })
    target_task = target_cells[1].strip()
    if target_task != task_id:
        _refuse({
            "code": "cross_record_violation",
            "detail": f"更正行任务 {task_id} 与被更正行任务 {target_task} "
                      f"不同；更正只能针对同任务",
        })
    if _task_intersects(target_task, completed_task_ids):
        _refuse({
            "code": "cross_record_violation",
            "detail": f"目标 {corrects_id} 属于完成态任务，检查 17 对其历史"
                      f"豁免、不再判定，无需更正",
        })
    if not requires_impact_evidence(
            target_task, target_cells[2].strip(), target_cells[5],
            active=_task_intersects(target_task, active_task_ids)):
        _refuse({
            "code": "cross_record_violation",
            "detail": f"目标 {corrects_id} 未被检查 17 判定（任务非活跃或"
                      f"类型不受判定），无需更正",
        })
    verdict = judge_user_impact_row(
        target_cells[3], target_cells[5], root)
    if verdict["status"] != "FAIL":
        _refuse({
            "code": "cross_record_violation",
            "detail": f"目标 {corrects_id} 当前判定是 {verdict['status']}，"
                      f"不是缺用户影响字段的 FAIL；破坏性变更须直接修正证据"
                      f"内容，更正不能替代迁移指南",
        })


def _task_row_state(governance_dir, task_id):
    """The task row's governed state (``triaged``/``dev``/...) or None.

    FIX-690 §3.8: the parking receipt names the flip command only for the
    three states that have an edge to ``blocked``; the writer never flips
    the row itself (the coordinator runs the existing command).
    """
    path = Path(governance_dir) / "plan-tracker.md"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    from task_priority import parse_task_dependencies, read_task_state
    try:
        tasks = parse_task_dependencies(text)
    except (RecursionError, ValueError):
        return None
    for task in tasks:
        if task.task_id == str(task_id):
            return read_task_state(task.status)
    return None


def _task_line_parking_receipt(governance_dir, task_id, evd_id):
    """FIX-690 §3.8 — what the coordinator must do with the task row.

    The task row flips only ``triaged``/``dev``/``review`` -> ``blocked``
    (contracts.TASK_TRANSITIONS); a terminal row keeps the evidence row and
    the disclosure only (design 5.3 item 17).  The writer never runs the
    flip: the command rides the receipt.
    """
    state = _task_row_state(governance_dir, task_id)
    reason = "换路径用尽停放，等待新信息（见 {0}）".format(evd_id)
    if state in ("triaged", "dev", "review"):
        command = ('task-row-update --task {0} --from {1} --to blocked '
                   '--reason "{2}" --refs governance_id={3}').format(
                       task_id, state, reason, evd_id)
        disclosure = ("任务行需要落到 blocked：执行 task_row_update_command"
                      "（只有 triaged/dev/review 可转）。")
    elif state in ("approved", "completed", "committed"):
        command = None
        disclosure = ("任务行状态 {0} 没有到 blocked 的边：不改任务行，只留"
                      "证据行与披露；V7d 仍能看到停放记录。".format(state))
    else:
        command = None
        disclosure = ("任务行状态未知（无该任务行或追踪文件不可读）：停放已记录，"
                      "任务行是否落到 blocked 由协调者核对。")
    return {"task_row_state": state,
            "task_row_update_required": state in ("triaged", "dev", "review"),
            "task_row_update_command": command,
            "parking_reason": reason,
            "disclosure": disclosure}


def _task_line_parking_cell_texts(task_id, switch_type, count, evd_id):
    """The parking row's description/basis (one physical line each)."""
    return {
        "description": (
            "目标对齐：任务 {0} 的审查线按任务连续换路径 {1} 次或换思路菜单"
            "用尽，已自动停放（换路径-停放）并留交接；解除停放要用 "
            "evidence-append --type 换路径 再登记并在 --description 或 "
            "--basis 写上新的用户裁决号 DEC-<n> 或新证据号 EVD-<n>。"
            "见 {2}。").format(task_id, count, evd_id),
        "basis": (
            "事实依据：任务 {0} 的连续换路径行达到阈值（{1} 次，最近一次用 "
            "{2}），该任务没有被接受的审查轮清零，按设计 3.8 停放并等待"
            "新信息（{3}）；解除通道是 evidence-append --type 换路径").format(
                task_id, count, switch_type, evd_id),
    }


def _path_line_decision(governance_dir, task_id, fields, evidence_text):
    """FIX-690 §3.3/§3.8 — the task-level line's decision at the write point.

    Reads the evidence ledger (the source of truth) and answers what this
    registration means: the new count, the used switch types and whether the
    parking row belongs to this write.  The caller runs it UNDER the target
    lock (N-5): a decision taken outside could go stale between two
    concurrent registrations and let a no-new-information path row follow
    the parking row, lifting the parking.  Raises ``StoreError`` for a
    refused registration (no new information on a parked line, unreadable
    state).
    """
    from goal_bridge import (
        LINE_PARK_AFTER_SWITCHES as path_park_limit,
        SWITCH_MENU as path_menu,
        task_line_new_information,
        task_line_state,
    )
    state = task_line_state(governance_dir, task_id)
    if not state.get("ok"):
        _refuse({
            "code": "manual_intervention",
            "detail": ("任务级审查线的状态无法核实（{0}）：证据账本是"
                       "事实源，修复后重试").format(state.get("reason")),
        })
    if state["parked_row"]:
        new_info = task_line_new_information(
            state, evidence_text, governance_dir=governance_dir,
            task_id=task_id)
        if not new_info["ok"]:
            _refuse({
                "code": "schema_violation",
                "detail": (
                    "该任务级审查线已停放（{0}）：再登记必须带新的用户"
                    "裁决号 DEC-<n> 或新证据号 EVD-<n>（写进 "
                    "--description 或 --basis）；补一条决定/证据行后"
                    "重试（{1}）").format(state["parked_row"],
                                       new_info["reason"]),
            })
    new_count = int(state["count"]) + 1
    used_types = set(state["used_types"]) | {fields["switch_type"]}
    # A parked line re-entered with NEW information is the way out: the row
    # is accepted and the parking row is NOT re-appended (the count still
    # grows, so the next registration without new information parks again —
    # the count never resets, design §3.3).
    parking_needed = (not state["parked_row"]
                      and (new_count >= path_park_limit
                           or len(used_types) >= len(path_menu)))
    task_line = {
        "count": new_count,
        "switch_type": fields["switch_type"],
        "used_types": sorted(used_types),
        "parked": parking_needed,
        "parked_evidence_id": None,
    }
    return task_line, parking_needed


def _recovered_task_line(governance_dir, task_id, fields):
    """N-8: the recovery payload's line disclosure, read from the world.

    The row is already in the evidence ledger but the operation ledger
    missed it; that ledger's own count/parking state decides what to report
    (the parking row id and the task-row command ride the receipt when the
    parking row is present).  Returns ``None`` when the state cannot be
    read — a recovery must still record the completed operation.
    """
    from goal_bridge import task_line_state
    state = task_line_state(governance_dir, task_id)
    if not state.get("ok"):
        return None
    task_line = {
        "count": state["count"],
        "switch_type": fields["switch_type"],
        "used_types": list(state["used_types"]),
        "parked": bool(state["parked_row"]),
        "parked_evidence_id": state["parked_row"],
        "recovered": True,
    }
    if state["parked_row"]:
        task_line.update(_task_line_parking_receipt(
            governance_dir, task_id, state["parked_row"]))
    return task_line


@_returns_payload
def evidence_append(*, task_id, evd_type, description, basis, artifacts="",
                    actor="governance-store", date=None, gate="G11",
                    conclusion="✅ 完成", refs=(), governance_dir,
                    repo_root=None, operation_id=None, dry_run=False,
                    now=None, expected_revision=None, timeout_seconds=10.0,
                    review_records=(), review_base=None, review_commit=None,
                    corrects=None, path_trigger_id="", path_trigger_review="",
                    path_switch_type="", path_unresolved_findings="",
                    path_line=""):
    """B-5: append one machine EVD row — skeleton hard-validated.

    Mechanical skeleton only: ID continuity (max hot + 1, archive collision
    refused), ISO date, 10-column shape with all cells non-empty, 目标对齐
    ≥ 30 chars, non-empty 事实依据 basis, typed ``--refs`` machine-checked
    per kind with the ``reference_validation`` state recorded IN the row.

    FIX-665 / DEC-558: optional ``corrects=EVD-<n>`` appends an explicit
    correction row. The relation rides the machine marker tail (``schema v1``
    unchanged); the target must already be a 10-column hot row of the same
    task, selected by Check 17, and currently FAILing a missing user-impact
    passage. The corrector row itself must be selected and PASS/WARN under
    the READ side's judge (``plan_impact.judge_user_impact_row``).

    FIX-690 §3.8 (K5): ``--type 换路径`` is the task-level review line's
    registration channel.  It requires the five path fields, runs the SAME
    ``goal_bridge.validate_path_record_fields`` validation as
    ``goal-bridge --action path-switch``, writes the machine marker
    segment, and counts the task's consecutive path rows; the third
    switch (or an exhausted menu) appends the ``换路径-停放`` row in the
    SAME write, and a parked line refuses a registration without a new
    DEC-<n>/EVD-<n>.  Direct-write rows without the marker never count.
    """
    now = now if now is not None else datetime.now()
    op_id = require_operation_id("evidence_append", operation_id) \
        if operation_id else new_operation_id()
    task_id = _require_text("--task", task_id)
    if not _TASK_ID_RE.match(task_id):
        _refuse({
            "code": "schema_violation",
            "detail": f"task id {task_id!r} must match PREFIX-NNN",
        })
    evd_type = _require_text("--type", evd_type)
    description = _require_text("--description", description)
    basis = _require_text("--basis", basis)
    actor = _require_text("--actor", actor)
    gate = _require_text("--gate", gate)
    conclusion = _require_text("--conclusion", conclusion)
    # FIX-665 F16: --corrects is append-typed at the CLI; normalize here and
    # refuse more than one relation per row (one auditable correction at a
    # time). A bare string is accepted for library callers.
    if corrects is None:
        corrects_values = []
    elif isinstance(corrects, str):
        corrects_values = [corrects] if corrects.strip() else []
    else:
        corrects_values = [str(value) for value in corrects]
    if len(corrects_values) > 1:
        _refuse({
            "code": "schema_violation",
            "detail": f"一次只接受一个 --corrects，收到 "
                      f"{len(corrects_values)} 个；更正关系一次一条可审计",
        })
    corrects_id = corrects_values[0].strip() if corrects_values else None
    if corrects_id is not None and not EVIDENCE_ID_RE.match(corrects_id):
        _refuse({
            "code": "schema_violation",
            "detail": f"--corrects 只接受 EVD-<数字> 形状，收到 "
                      f"{corrects_id!r}",
        })
    if corrects_id is not None and review_records:
        _refuse({
            "code": "schema_violation",
            "detail": "--corrects 与 --review-record 不可同用；更正记录用"
                      "普通描述段落，审查事实另写一行",
        })
    # B4-1 (FIX-405 batch): the Check 17 intake mirror runs BEFORE any
    # write — a malformed 用户影响 passage is refused with zero bytes
    # written (the post-write row validator re-runs the same predicate for
    # structural parity).
    _validate_user_impact_passage(description)
    date_str = _require_date("--date", date) if date \
        else now.date().isoformat()
    if expected_revision is not None:
        _require_int("--expected-revision", expected_revision)
    SCHEMA_WINDOW.require_supported("evidence_append", SCHEMA_VERSION)
    typed_refs = _parse_refs(list(refs))
    governance_dir, target, root = _append_context(
        governance_dir, repo_root, EVIDENCE_FILE_NAME)
    checked_refs = _validate_refs(typed_refs, root, governance_dir)
    # ── FIX-690 §3.3/§3.8: the task-level review line's path channel ────
    # 直写 evidence-log.md 不是常规通道; this branch runs the SAME field
    # validation as goal-bridge --action path-switch, writes the machine
    # marker, and lets the WRITER decide the count/parking in the same
    # locked write (the ledger is the source of truth).
    path_mode = evd_type.strip() == PATH_SWITCH_EVD_TYPE
    if evd_type.strip() == PATH_SWITCH_PARKED_EVD_TYPE:
        # N-4: the parking row is a writer-produced record of the SAME write
        # that reaches the limit; a direct write of that type would FORGE a
        # parking (a parked row with no real limit) and then refuse every
        # later review registration — not lift one.
        _refuse({
            "code": "schema_violation",
            "detail": ("--type 换路径-停放 由写入器在换路径行达到阈值时同一笔"
                       "写入里产出，不能直接登记（直写会伪造停放、拦截所有"
                       "审查登记）；要解除停放，用 --type 换路径 并带上新的"
                       "用户裁决 DEC-<n> 或新证据 EVD-<n>"),
        })
    path_fields = None
    task_line = None
    parking_needed = False
    path_evidence_text = None
    if path_mode:
        from goal_bridge import (
            render_path_switch_marker,
            validate_path_record_fields,
        )
        if not all(str(value or "").strip() for value in (
                path_trigger_id, path_trigger_review, path_switch_type,
                path_unresolved_findings, path_line)):
            _refuse({
                "code": "schema_violation",
                "detail": "--type 换路径 requires --path-trigger-id, "
                          "--path-trigger-review, --path-switch-type, "
                          "--path-unresolved-findings and --path-line "
                          "(the same fields goal-bridge --action "
                          "path-switch validates)",
            })
        fields, problem = validate_path_record_fields(
            trigger_id=path_trigger_id,
            trigger_review=path_trigger_review,
            switch_type=path_switch_type,
            line=path_line,
            unresolved_findings=path_unresolved_findings)
        if problem:
            _refuse({"code": "schema_violation", "detail": problem})
        path_fields = fields
        # The declaration scan keeps the pre-fix input shape: the marker
        # (which carries caller-supplied finding text) is appended after
        # this snapshot, so the marker itself can never count as the new
        # DEC/EVD information it is supposed to name.
        path_evidence_text = " ".join([
            description, basis, artifacts,
            " ".join(str(item.value) for item in typed_refs)])
        basis = (str(basis).rstrip() + " "
                 + render_path_switch_marker(fields)).strip()
    # FIX-665 F6/F18: ONE judgment-set computation per append — the paragraph
    # requirement (validator), the correction self-check and the target check
    # all read the same read-side active/completed predicate.
    active_task_ids, completed_task_ids = _impact_task_sets(governance_dir)
    validator = _evidence_row_validator_for(active_task_ids,
                                            completed_task_ids)
    if corrects_id is not None:
        corrects_refs_cell = _evidence_artifacts(artifacts, checked_refs)
        if not requires_impact_evidence(
                task_id, evd_type, corrects_refs_cell,
                active=_task_intersects(task_id, active_task_ids)):
            _refuse({
                "code": "schema_violation",
                "detail": "更正行未被检查 17 选中；请用 --type 影响分析，"
                          "或在 --artifacts/--refs 引用产品代码路径",
            })
        from plan_impact import judge_user_impact_row
        corrector_verdict = judge_user_impact_row(
            description, corrects_refs_cell, root)
        if corrector_verdict["status"] not in ("PASS", "WARN"):
            _refuse({
                "code": "schema_violation",
                "detail": "更正记录必须自身 PASS 或 WARN；当前读侧判定为 "
                          f"{corrector_verdict['status']}"
                          f"（{'；'.join(corrector_verdict['issues'])}）",
            })
    request = {
        "command": "evidence-append", "task": task_id, "type": evd_type,
        "description": description, "basis": basis, "artifacts": artifacts,
        "actor": actor, "date": date_str, "gate": gate,
        "conclusion": conclusion,
        "refs": [{"kind": r.kind, "value": r.value} for r in typed_refs],
    }
    if corrects_id is not None:
        # Only the presence of a relation changes the operation fingerprint;
        # rows without --corrects keep the pre-fix fingerprint shape.
        request["corrects"] = corrects_id
    if path_fields is not None:
        # The path fields change the written rows, so they are part of the
        # idempotency fingerprint.  The parking DECISION is state-dependent
        # and deliberately absent (N-5): it is recomputed under the target
        # lock, and a replay compares the request, not a stale decision.
        request["path_switch"] = dict(path_fields)
    if not review_records and (review_base is not None or review_commit is not None):
        _refuse({"code": "schema_violation", "detail": "--review-base/--review-commit require --review-record"})
    if review_records:
        request.update(review_records=list(review_records), review_base=review_base, review_commit=review_commit)
    fingerprint = _fingerprint(request)
    marker = f"governance-store evidence-append {op_id}"

    if review_records:
        # A completed write is replayable even after the original index has moved.
        # Derive before opening a lock so a failed proof leaves the project untouched.
        already_written = (not dry_run and operation_id and
                           (op_id in _load_ledger(governance_dir)["operations"]
                            or marker.encode() in _read_bytes(target)))
        review_object = _locate_review_object(description, basis)
        if not already_written:
            description, basis = _review_evidence(description, basis, governance_dir.parent,
                                                  task_id, review_records, review_base,
                                                  review_commit, fingerprint, review_object)
            _validate_declared_evidence(description, basis)
    elif requires_impact_evidence(task_id, evd_type, _evidence_artifacts(artifacts, checked_refs)):
        _validate_declared_evidence(description, basis)

    def input_cells(description, basis):
        return _evidence_cells(evd_id="", task_id=task_id, evd_type=evd_type, description=description,
                               basis=basis, artifacts=artifacts, actor=actor, date_str=date_str,
                               gate=gate, conclusion=conclusion, refs=checked_refs, op_id=op_id,
                               corrects=corrects_id)

    def prepare_cells():
        if review_records:
            source = [request["description"], request["basis"]]
            raw_cells = input_cells(*source)
            layout_cells = raw_cells
            match, _ = review_object
            if match is not None:
                index, span, _ = match
                # Only JSON formatting inside this exact replacement span disappears from the row.
                text = source[index]
                source[index] = text[:span.start] + "{}" + text[span.stop:]
                layout_cells = input_cells(*source)
            _validate_input_cells("evidence cell", layout_cells, raw_cells)
            if already_written:
                return None  # Only replay or fingerprint-checked recovery is possible under the lock.
        cells = input_cells(description, basis)
        _cells_no_newline("evidence cell", cells)
        return cells

    cells = _validate_before_append(target, op_id, expected_revision, prepare_cells, dry_run=dry_run)

    def parking_cells(evd_id):
        texts = _task_line_parking_cell_texts(
            task_id, path_fields["switch_type"], task_line["count"], evd_id)
        return _evidence_cells(
            evd_id=evd_id, task_id=task_id,
            evd_type=PATH_SWITCH_PARKED_EVD_TYPE,
            description=texts["description"], basis=texts["basis"],
            artifacts=PATH_SWITCH_PARKING_ARTIFACTS, actor=actor,
            date_str=date_str, gate=gate, conclusion="已停放",
            refs=[], op_id=op_id)

    plan_holder = {}

    def build_rows(text):
        """The primary row and, when the line is exhausted, the parking row.

        FIX-690 §3.8: the parking row is appended in the SAME write; its id
        is the next free EVD number after the primary row (archive
        collisions refused like every other id assignment).

        D11a (FEAT-148): fields over the calibrated threshold (or a row over
        the row threshold) are externalized to the task's artifacts file; the
        hot row keeps the pointer/fingerprint + a short summary and the
        old-version-read anchors.  The body file itself is written by the
        caller BEFORE the hot row (see ``_write_external_body_file``).
        """
        # FIX-665 F4: the SAME target validation as the real write path runs
        # on the full decoded ledger before the row id is even assigned.
        if corrects_id is not None:
            _validate_correction_target(
                text, corrects_id, task_id, root, active_task_ids,
                completed_task_ids, governance_dir)
        cells[0] = _next_row_id(governance_dir, text, EVD_ROW_PREFIX)
        try:
            plan = evidence_body.plan_externalization(
                cells, task_id=task_id, operation_id=op_id,
                render_row=_render_row)
        except evidence_body.RowTooLongError as exc:
            _refuse(_error_result(op_id, "schema_violation", "row_too_long: " + str(exc)))
        plan_holder["plan"] = plan
        primary_cells = plan["hot_cells"] if plan is not None else cells
        rows = [_render_evidence_row(primary_cells)]
        if not parking_needed:
            return rows
        # The parking row is the NEXT free id after the primary row; feed
        # the id scan the ledger with the primary row appended (a missing
        # file-final newline must not glue the row onto the previous line).
        base = text if text.endswith(("\n", "\r")) else text + "\n"
        rows.append(_render_evidence_row(parking_cells(_next_row_id(
            governance_dir, base + rows[0], EVD_ROW_PREFIX))))
        return rows

    if dry_run:
        if path_fields is not None:
            # A preview, not the decision of record: the real write decides
            # again under the target lock (N-5).
            task_line, parking_needed = _path_line_decision(
                governance_dir, task_id, path_fields, path_evidence_text)
        preview = _dry_run_append(
            target, build_rows,
            validator=validator, op_id=op_id,
            fingerprint=fingerprint, checked_refs=checked_refs)
        preview_plan = plan_holder.get("plan")
        if preview_plan is not None:
            preview["external_body"] = {
                "path": preview_plan["relative_path"],
                "sha256": preview_plan["sha256"],
                "fields": preview_plan["fields"],
                "bytes": preview_plan["payload_size"],
                "written": False,
            }
        return preview

    with _TargetLock(target, timeout_seconds):
        original = _read_append_base(target, op_id, expected_revision)
        text = _decode_utf8(target, original)
        ledger = _load_ledger(governance_dir)
        existing = ledger["operations"].get(op_id)
        if existing is not None:
            decision = decide_operation_replay(
                existing.get("input_fingerprint"), fingerprint)
            if decision == "replay":
                return _replay_payload(existing)
            _refuse(_error_result(
                op_id, "operation_id_conflict",
                "operation id already recorded with a DIFFERENT payload — "
                "mint a new operation id (a stored result is never reused "
                "for a different payload)",
                observed_revision=len(original)))
        # Ledger miss: the world decides (查世界不信日志). A row carrying
        # this operation marker is a crashed prior attempt — recover,
        # never re-append.
        if marker in text:
            stored_line = next(line for line in text.splitlines() if marker in line)
            stored_cells = _split_row(stored_line)
            saved = None
            if len(stored_cells) == EVIDENCE_COLUMNS:
                _, facts, _ = structured_fact_result(stored_cells[3], stored_cells[4], machine_attested=True)
                saved_review = facts.get("review") if isinstance(facts, dict) else None
                saved = saved_review.get("input_fingerprint") if isinstance(saved_review, dict) else None
                if saved is None and (
                        evidence_body.find_pointer(stored_cells[3])
                        or evidence_body.find_pointer(stored_cells[4])):
                    # D11a/N1: the review fingerprint JSON may live in the
                    # external body now; resolve it before judging recovery.
                    _resolved = evidence_body.resolve_row_fields(
                        stored_cells[3], stored_cells[4], governance_dir)
                    if _resolved["issues"]:
                        _refuse(_error_result(
                            op_id, "manual_intervention",
                            "cannot verify crashed review evidence: external "
                            "body unreadable/missing — "
                            + "；".join(item.get("text", "")
                                       for item in _resolved["issues"])))
                    _, facts, _ = structured_fact_result(
                        _resolved["description"], _resolved["fact_basis"],
                        machine_attested=True)
                    saved_review = (facts.get("review")
                                    if isinstance(facts, dict) else None)
                    saved = (saved_review.get("input_fingerprint")
                             if isinstance(saved_review, dict) else None)
                    if saved is None and review_records:
                        _refuse(_error_result(
                            op_id, "manual_intervention",
                            "cannot verify crashed review evidence: external "
                            "body carries no review input_fingerprint"))
            if (review_records or saved) and saved != fingerprint:
                _refuse(_error_result(op_id, "operation_id_conflict",
                                      "persisted review evidence belongs to a different request",
                                      observed_revision=len(original)))
            _recover_append(
                governance_dir, op_id, "evidence-append", task_id,
                fingerprint, marker, len(original), now)
            recovered = {"operation_id": op_id, "code": RESULT_OK,
                         "new_revision": len(original),
                         "observed_revision": None,
                         "execution": "succeeded", "detail": None}
            if path_fields is not None:
                # N-8: the row (and possibly the parking row) is in the
                # world; the receipt names the parking row id and the
                # task-row command when that row is present.
                recovered_line = _recovered_task_line(
                    governance_dir, task_id, path_fields)
                if recovered_line is not None:
                    recovered["task_line"] = recovered_line
            payload = _replay_payload(
                {"result": recovered}, source="world_recovery")
            if "task_line" in recovered:
                payload["task_line"] = recovered["task_line"]
            return payload
        if cells is None:
            _refuse(_error_result(op_id, "revision_conflict",
                                  "review evidence disappeared before replay; re-read the target and retry",
                                  observed_revision=len(original)))
        # FIX-665 F4: target validation lives on the REAL write path too —
        # after replay/conflict/recovery (already persisted operations are
        # never re-judged) and before the next id / any byte write.
        if corrects_id is not None:
            _validate_correction_target(
                text, corrects_id, task_id, root, active_task_ids,
                completed_task_ids, governance_dir)
        if path_fields is not None:
            # N-5: the count/parking/new-information decision is taken HERE,
            # under the same lock as the write, from the ledger that the
            # write is about to extend — never from a pre-lock read another
            # registration may have invalidated.
            task_line, parking_needed = _path_line_decision(
                governance_dir, task_id, path_fields, path_evidence_text)
        rows = build_rows(text)
        evd_id = _split_row(rows[0])[0]
        # FIX-439: the FULL row validator runs BEFORE any byte is written
        # (DoD 1 as written: fully validated before the target is opened for
        # writing). Until this fix the content checks (目标对齐 skeleton,
        # 事实依据 payload, 用户影响 subfields) lived ONLY on the post-write
        # reread leg, so a schema_violation was returned with the row ALREADY
        # persisted — the external-host incident measured a refused EVD row
        # surviving in the evidence log (incident-20261006 §5). The post-write
        # reread below still re-runs the same validator, but only for
        # structural parity (DoD 4), never as the first line of defense.
        for row_text in rows:
            validator(row_text, op_id)
        plan = plan_holder.get("plan")
        if plan is not None:
            # D11a write order: body file first (written + re-read/fingerprint
            # verified), then the hot row, then the receipt.  A body write
            # failure refuses here — no row is written, so no dangling pointer
            # can exist.  A row write failure AFTER this leaves an unreferenced
            # body file, which the external-body check reports as WARN
            # (reverse reconciliation: report only, never delete).
            _write_external_body_file(governance_dir, op_id, plan)
        new_bytes = _append_rows_bytes(original, rows)
        _atomic_write_bytes(target, new_bytes)
        _post_write_append_check(
            target, original, rows[0], op_id, marker,
            validator=validator, extra_rows=rows[1:])
        revision = len(_read_bytes(target))

        def record(operation_ledger):
            operation_ledger["operations"][op_id] = _ledger_entry(
                op_id, "evidence-append", task_id, fingerprint,
                status="ok", revision=revision, now=now)

        _ledger_transaction(governance_dir, record, timeout_seconds)
        result = _ok_result(
            op_id, revision, detail=f"appended {evd_id} to {target}",
            row_id=evd_id, command="evidence-append",
            idempotency_model=IDEMPOTENCY_MODEL)
        if plan is not None:
            result["external_body"] = {
                "path": plan["relative_path"],
                "sha256": plan["sha256"],
                "fields": plan["fields"],
                "bytes": plan["payload_size"],
                "row_bytes": plan["hot_row_bytes"],
                "written": True,
            }
        if task_line is not None:
            if parking_needed:
                parking_id = _split_row(rows[1])[0]
                task_line["parked_evidence_id"] = parking_id
                task_line.update(_task_line_parking_receipt(
                    governance_dir, task_id, parking_id))
            result["task_line"] = task_line
        return result


def _write_external_body_file(governance_dir, op_id, plan):
    """Write + re-read/verify the D11a external body file (immutable object).

    Failure refuses the whole append BEFORE any hot-row byte is written.
    An existing file with identical bytes is reused (retry-safe); different
    bytes under the same operation id are an operation_id_conflict.
    """
    relative_path = plan["relative_path"]
    expected = plan["sha256"]
    try:
        target = Path(evidence_body.artifact_absolute_path(
            governance_dir, relative_path))
    except ValueError as exc:
        _refuse(_error_result(op_id, "schema_violation", str(exc)))
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            existing = target.read_bytes()
            if existing != plan["payload_bytes"]:
                _refuse(_error_result(
                    op_id, "operation_id_conflict",
                    f"external body file {relative_path} already exists with "
                    f"different content — the object is immutable; mint a "
                    f"new operation id"))
                return
        else:
            _atomic_write_bytes(target, plan["payload_bytes"])
        reread = target.read_bytes()
    except OSError as exc:
        _refuse(_error_result(
            op_id, "manual_intervention",
            f"external body write failed for {relative_path}: {exc} — the "
            f"hot row was NOT written (no dangling pointer)"))
        return
    actual = evidence_body.sha256_bytes(reread)
    if actual != expected:
        _refuse(_error_result(
            op_id, "manual_intervention",
            f"external body reread fingerprint mismatch for {relative_path}: "
            f"expected {expected}, got {actual} — the hot row was NOT written"))
    return None


def _recover_append(governance_dir, op_id, command, task_id, fingerprint,
                    marker, revision, now):
    """Crash recovery: the row is in the world, the ledger missed it —
    record the operation as done (idempotent, no re-append)."""

    def record(operation_ledger):
        if op_id in operation_ledger["operations"]:
            return
        operation_ledger["operations"][op_id] = _ledger_entry(
            op_id, command, task_id, fingerprint, status="ok",
            revision=revision, now=now)
        operation_ledger["operations"][op_id]["result"]["detail"] = (
            f"recovered from world state (marker present)")

    _ledger_transaction(governance_dir, record)


# ── decision-append (B-2) ────────────────────────────────────────────────────


def _decision_cells(*, dec_id, date_str, decider, content, basis, op_id,
                    premise=None):
    marker = (f"（机器写入：governance-store decision-append {op_id}；"
              f"schema v{SCHEMA_VERSION}）")
    # FIX-463: the premise declaration rides INSIDE the machine marker tail
    # (append-only discipline holds — the row keeps its 5 verbatim cells;
    # premise_tracker.parse_decision_premise reads the tail back out).
    if premise is not None:
        marker = (f"（机器写入：governance-store decision-append {op_id}；"
                  f"schema v{SCHEMA_VERSION}；"
                  f"premise={{observable:{premise['observable']},"
                  f"threshold:{premise['threshold']}}}）")
    raw_basis = f"{basis} {marker}" if basis else marker
    cells = [dec_id, date_str, decider, content, raw_basis.strip()]
    _validate_input_cells("decision cell", cells, [*cells[:-1], raw_basis])
    return cells


def _render_decision_row(cells):
    row_text = _render_row(cells)
    _validate_row_shape(row_text, expected_columns=DEC_COLUMNS,
                        mandatory=DEC_MANDATORY_CELLS, ledger="decision", source_cells=cells)
    return row_text


def _build_decision_row(*, dec_id, date_str, decider, content, basis, op_id, premise=None):
    cells = _decision_cells(dec_id=dec_id, date_str=date_str, decider=decider, content=content,
                            basis=basis, op_id=op_id, premise=premise)
    return _render_decision_row(cells)


def _decision_row_validator(row_text, op_id):
    cells = _validate_row_shape(row_text, expected_columns=DEC_COLUMNS,
                                mandatory=DEC_MANDATORY_CELLS, ledger="decision")
    if not _DATE_RE.match(cells[1]):
        _refuse({
            "code": "schema_violation",
            "detail": f"decision date cell {cells[1]!r} is not ISO "
                      f"YYYY-MM-DD",
        })
    if f"decision-append {op_id}" not in row_text:
        _refuse({
            "code": "manual_intervention",
            "detail": "row lost its machine provenance marker",
        })


@_returns_payload
def decision_append(*, decider, content, basis="", date=None,
                    governance_dir, repo_root=None, operation_id=None,
                    dry_run=False, now=None, expected_revision=None,
                    timeout_seconds=10.0,
                    premise_observable=None, premise_threshold=None):
    """B-2: append one machine DEC row (ID 连续 / 日期 / 决策者 / 内容).

    The live hot-file row shape is 5 cells (DEC-147…DEC-221 convention);
    the four mandatory cells 编号/日期/决策人/决策内容 must be non-empty; the
    trailing 依据 cell is present and carries the machine provenance
    marker.  The record is appended as the LAST item of the authoritative
    artifact (md: an end-of-file row — the live convention; JSON: the
    last record).

    FEAT-061 authority routing (C1-ARCH-01): the request is routed by the
    persisted authority marker (``decision_repository.load_authority`` —
    absent marker = the initial md world, byte-identical behavior to the
    pre-FEAT-061 writer).  Frozen authority states reject writes
    structurally (C1-ARCH-02 冻结完成 = 新写入被拒绝); the JSON backend
    routes to :func:`_decision_append_json` (same external contract: same
    arguments, same result envelope, same exit-code scale — only the
    storage behind the linearized commit changes).  The lazy import keeps
    the module graph acyclic (decision_repository imports this module's
    lock/atomic-write/row-splitter primitives at its module level).
    """
    now = now if now is not None else datetime.now()
    op_id = require_operation_id("decision_append", operation_id) \
        if operation_id else new_operation_id()
    decider = _require_text("--decider", decider)
    content = _require_text("--content", content)
    if basis is None:
        basis = ""
    if not isinstance(basis, str):
        _refuse({
            "code": "schema_violation",
            "detail": f"--basis must be a string, got "
                      f"{type(basis).__name__}",
        })
    date_str = _require_date("--date", date) if date \
        else now.date().isoformat()
    if expected_revision is not None:
        _require_int("--expected-revision", expected_revision)
    # FIX-463: premise declaration — optional, but the two flags travel
    # together; observable is a closed enum, threshold a positive int (the
    # invalidator's judgement lives in premise_tracker.premise_status).
    premise = None
    if premise_observable is not None or premise_threshold is not None:
        if premise_observable is None or premise_threshold is None:
            _refuse({
                "code": "schema_violation",
                "detail": "--premise-observable and --premise-threshold "
                          "must be given together",
            })
        if premise_observable not in ("bypass_count", "recurrence_count",
                                      "red_ci_hours"):
            _refuse({
                "code": "schema_violation",
                "detail": f"--premise-observable must be one of "
                          f"bypass_count|recurrence_count|red_ci_hours, "
                          f"got {premise_observable!r}",
            })
        if not isinstance(premise_threshold, int) \
                or isinstance(premise_threshold, bool) \
                or premise_threshold < 1:
            _refuse({
                "code": "schema_violation",
                "detail": f"--premise-threshold must be a positive integer, "
                          f"got {premise_threshold!r}",
            })
        premise = {"observable": premise_observable,
                   "threshold": premise_threshold}
    SCHEMA_WINDOW.require_supported("decision_append", SCHEMA_VERSION)

    # ── FEAT-061: authority routing (before target resolution — the JSON
    #    backend does not require decision-log.md to exist, e.g. while a
    #    projection is pending for repair) ────────────────────────────────
    from decision_repository import FROZEN_STATES, load_authority
    authority = load_authority(governance_dir)
    if authority["state"] in FROZEN_STATES:
        _refuse({
            "code": "illegal_transition",
            "detail": f"decision writes are FROZEN: authority state "
                      f"{authority['state']} (migration "
                      f"{authority.get('migration_id')!r}) — a freeze is "
                      f"closed exactly when new writes are rejected "
                      f"(C1-ARCH-02); retry after the migration completes "
                      f"or aborts",
            "observed_state": authority["state"],
            "observed_epoch": authority["epoch"],
        })
    fingerprint = _fingerprint({
        "command": "decision-append", "decider": decider,
        "content": content, "basis": basis, "date": date_str,
        "premise_observable": premise_observable,
        "premise_threshold": premise_threshold,
    })
    marker = f"governance-store decision-append {op_id}"
    if authority["backend"] == "json":
        return _decision_append_json(
            decider=decider, content=content, basis=basis,
            date_str=date_str, governance_dir=governance_dir,
            repo_root=repo_root, op_id=op_id, fingerprint=fingerprint,
            marker=marker, expected_revision=expected_revision,
            dry_run=dry_run, now=now, timeout_seconds=timeout_seconds,
            premise=premise, authority=authority)

    governance_dir, target, _root = _append_context(
        governance_dir, repo_root, DECISION_FILE_NAME)

    def prepare_cells():
        return _decision_cells(dec_id="", date_str=date_str, decider=decider, content=content,
                               basis=basis, op_id=op_id, premise=premise)

    cells = _validate_before_append(target, op_id, expected_revision, prepare_cells, dry_run=dry_run)

    def build(text):
        cells[0] = _next_row_id(governance_dir, text, DEC_ROW_PREFIX)
        return _render_decision_row(cells)

    if dry_run:
        return _dry_run_append(
            target, build,
            validator=_decision_row_validator, op_id=op_id,
            fingerprint=fingerprint, checked_refs=[])

    with _TargetLock(target, timeout_seconds):
        # ── FEAT-061 / REVIEW-FEAT-061-CODE-R0 P0-F1: in-lock authority
        # revalidation.  The entry check happens WITHOUT any lock — a
        # writer descheduled between the entry check and this critical
        # section can be crossed by the migration's linearization point
        # (cutover/rollback).  Re-validating epoch+state+backend inside
        # the target lock closes that window on BOTH legs (the lock is
        # the same mutual exclusion the migration controller uses, so
        # under lock hold the marker cannot move again).
        authority = _revalidate_authority_in_lock(
            governance_dir, authority, timeout_seconds)
        original = _read_append_base(target, op_id, expected_revision)
        text = _decode_utf8(target, original)
        ledger = _load_ledger(governance_dir)
        existing = ledger["operations"].get(op_id)
        if existing is not None:
            decision = decide_operation_replay(
                existing.get("input_fingerprint"), fingerprint)
            if decision == "replay":
                return _replay_payload(existing)
            _refuse(_error_result(
                op_id, "operation_id_conflict",
                "operation id already recorded with a DIFFERENT payload — "
                "mint a new operation id",
                observed_revision=len(original)))
        if marker in text:
            _recover_append(
                governance_dir, op_id, "decision-append", "", fingerprint,
                marker, len(original), now)
            return _replay_payload(
                {"result": {"operation_id": op_id, "code": RESULT_OK,
                            "new_revision": len(original),
                            "observed_revision": None,
                            "execution": "succeeded", "detail": None}},
                source="world_recovery")
        dec_id = _next_row_id(governance_dir, text, DEC_ROW_PREFIX)
        cells[0] = dec_id
        row_text = _render_decision_row(cells)
        # FIX-439: same pre-write validation order the JSON leg already has
        # (it validates at build time) — a refusal must leave zero bytes
        # persisted on the md leg too, never a written row plus an error.
        _decision_row_validator(row_text, op_id)
        new_bytes = _append_row_bytes(original, row_text)
        _atomic_write_bytes(target, new_bytes)
        _post_write_append_check(
            target, original, row_text, op_id, marker,
            validator=_decision_row_validator)
        revision = len(_read_bytes(target))

        def record(operation_ledger):
            operation_ledger["operations"][op_id] = _ledger_entry(
                op_id, "decision-append", "", fingerprint, status="ok",
                revision=revision, now=now,
                authority={"state": authority["state"],
                           "epoch": authority["epoch"],
                           "generation": authority["generation"],
                           "backend": authority["backend"]})

        _ledger_transaction(governance_dir, record, timeout_seconds)
        return _ok_result(
            op_id, revision, detail=f"appended {dec_id} to {target}",
            row_id=dec_id, command="decision-append",
            idempotency_model=IDEMPOTENCY_MODEL)


def _revalidate_authority_in_lock(governance_dir, entry_authority,
                                  timeout_seconds=10.0):
    """FEAT-061 / REVIEW-FEAT-061-CODE-R0 P0-F1 — in-lock authority
    revalidation shared by BOTH decision-append legs.

    The entry-time authority check runs WITHOUT any lock, so the
    migration's single linearization point (the atomic authority-marker
    replace, C1-ARCH-01) can cross the scheduling gap between the entry
    check and the target-lock critical section.  Under the target lock —
    the SAME mutual exclusion every authority transition acquires — the
    marker is stable, so one fenced re-read here closes the window
    completely:

    * ``expected_epoch=entry epoch`` — any linearization (freeze/activate/
      rollback) bumped the epoch → ``revision_conflict`` with the observed
      epoch; the caller re-judges from the new world (never writes a
      record that only the projection face would carry).
    * frozen state re-check — a freeze that started after the entry check
      rejects the write (C1-ARCH-02 冻结完成 = 新写入被拒绝).
    * backend re-check — the leg executing must still own the authority;
      a flipped backend routes the caller back to decision_append.
    """
    from decision_repository import FROZEN_STATES, load_authority
    entry_epoch = entry_authority["epoch"]
    authority = load_authority(governance_dir, expected_epoch=entry_epoch)
    if authority["state"] in FROZEN_STATES:
        _refuse({
            "code": "illegal_transition",
            "detail": f"decision writes are FROZEN (in-lock revalidation): "
                      f"authority state {authority['state']} (migration "
                      f"{authority.get('migration_id')!r}) — the entry "
                      f"check passed before the freeze linearized "
                      f"(C1-ARCH-02); retry after the migration completes "
                      f"or aborts",
            "observed_state": authority["state"],
            "observed_epoch": authority["epoch"],
        })
    if authority["backend"] != entry_authority["backend"]:
        _refuse({
            "code": "revision_conflict",
            "detail": f"authority backend flipped between the entry check "
                      f"({entry_authority['backend']}) and the target lock "
                      f"({authority['backend']}) — refusing this leg; "
                      f"re-issue the append against the current authority",
            "observed_backend": authority["backend"],
            "observed_epoch": authority["epoch"],
        })
    return authority


def _decision_append_json(*, decider, content, basis, date_str,
                          governance_dir, repo_root, op_id, fingerprint,
                          marker, expected_revision, dry_run, now,
                          timeout_seconds, premise=None, authority):
    """FEAT-061 — the JSON-backend leg of the decision write service
    (Layer 2; storage codecs come from the Layer 3 adapter).

    Contract invariants (identical to the md leg by construction):

    * same validation (``_build_decision_row`` + ``_decision_row_validator``
      build and re-validate the row — the JSON record's cells ARE the
      split of that validated row, so a JSON-era row is byte-identical to
      what the md convention would carry — the C1-ARCH-07 rollback
      compatibility window holds by construction);
    * same CAS channel: ``expected_revision`` compares byte lengths of the
      authoritative artifact (decision-store.json here);
    * same idempotency model: ledger replay first, then WORLD recovery via
      the operation marker in the store's record provenance (crash between
      store write and ledger write never re-appends; a pre-cutover writer
      resuming after the switch (case ④) finds its marker in the migrated
      records);
    * same crash protocol shape: atomic store write → ledger record
      (world-judging resume, FEAT-060 pattern);
    * projection attempt after the commit (C1-ARCH-06): the commit is
      real when the store write landed; a failed/blocked projection is
      persisted as ``pending`` in the projection checkpoint and surfaced
      as ``projection_status`` in the payload (exit code stays 0 — the
      freshness gate, not the exit code, is what blocks publishing stale
      evidence).  Retrying the same operation replays — it never
      re-appends and never re-projects twice.
    """
    governance_dir = Path(governance_dir)
    from decision_repository import (
        JSON_STORE_FILE,
        load_json_store,
        next_decision_id,
        project_store_to_markdown,
        write_projection_checkpoint,
    )
    json_target = governance_dir / JSON_STORE_FILE

    def _payload_with_projection(payload, projection):
        if projection is not None:
            payload["projection_status"] = {
                "status": projection["status"],
                "input_store_digest": projection.get(
                    "input_store_digest"),
                "md_digest": projection.get("md_digest"),
            }
        return payload

    if dry_run:
        if not json_target.is_file():
            _refuse({
                "code": "manual_intervention",
                "detail": f"{json_target} does not exist — the JSON store "
                          f"is created by the migration activation, never "
                          f"by an append",
            })
        store = load_json_store(json_target)
        archive_numbers = _scan_archive_ids(governance_dir, DEC_ROW_PREFIX)
        dec_id = next_decision_id(store["records"],
                                  archive_numbers=archive_numbers)
        row_text = _build_decision_row(
            dec_id=dec_id, date_str=date_str, decider=decider,
            content=content, basis=basis, op_id=op_id, premise=premise)
        _decision_row_validator(row_text, op_id)
        return {
            "dry_run": True,
            "operation_id": op_id,
            "input_fingerprint": fingerprint,
            "backend": "json",
            "next_id": dec_id,
            "row": row_text,
            "refs": [],
            "target": str(json_target),
            "bytes_written": 0,
            "code": RESULT_OK,
            "error": False,
        }

    def prepare_cells():
        return _decision_cells(dec_id="", date_str=date_str, decider=decider, content=content,
                               basis=basis, op_id=op_id, premise=premise)

    cells = _validate_before_append(json_target, op_id, expected_revision, prepare_cells, json_store=True)

    with _TargetLock(json_target, timeout_seconds):
        # ── FEAT-061 / REVIEW-FEAT-061-CODE-R0 P0-F1 (json leg): the same
        # in-lock authority revalidation as the md leg — the entry check
        # is lock-free, so a rollback/cutover linearization may cross the
        # scheduling gap before this critical section is entered.
        authority = _revalidate_authority_in_lock(
            governance_dir, authority, timeout_seconds)
        original = _read_append_base(json_target, op_id, expected_revision, json_store=True)
        store = load_json_store(json_target)
        ledger = _load_ledger(governance_dir)
        existing = ledger["operations"].get(op_id)
        if existing is not None:
            decision = decide_operation_replay(
                existing.get("input_fingerprint"), fingerprint)
            if decision == "replay":
                return _replay_payload(existing)
            _refuse(_error_result(
                op_id, "operation_id_conflict",
                "operation id already recorded with a DIFFERENT payload — "
                "mint a new operation id",
                observed_revision=len(original)))
        for record in store["records"]:
            provenance = record.get("provenance") or {}
            if provenance.get("op_id") == op_id:
                # World recovery (查世界不信日志): the record is in the
                # store, the ledger missed it — case ④'s pre-cutover
                # writer resuming after the switch lands here too.
                _recover_append(
                    governance_dir, op_id, "decision-append", "",
                    fingerprint, marker, len(original), now)
                return _replay_payload(
                    {"result": {"operation_id": op_id, "code": RESULT_OK,
                                "new_revision": len(original),
                                "observed_revision": None,
                                "execution": "succeeded", "detail": None}},
                    source="world_recovery")
        archive_numbers = _scan_archive_ids(governance_dir, DEC_ROW_PREFIX)
        dec_id = next_decision_id(store["records"],
                                  archive_numbers=archive_numbers)
        cells[0] = dec_id
        row_text = _render_decision_row(cells)
        _decision_row_validator(row_text, op_id)
        cells = _split_row(row_text)
        new_record = {
            "id": dec_id,
            "shape": "live5",
            "cells": cells,
            "row_raw": row_text,
            "source_line": None,
            "provenance": {"op_id": op_id, "marker": marker},
            "date": date_str,
            "decider": decider,
            "content": content,
            "basis": cells[4],
        }
        # REVIEW-FEAT-061-CODE-R0 P0-F2: rebuild from the loaded store
        # DICT (not a four-key literal) — optional legal top-level keys
        # such as ``duplicate_acceptances`` (勘正对 acceptance, persisted
        # IN the store) must survive the append; dropping them would make
        # the post-write reread refuse the very store this append just
        # wrote (a self-inflicted brick).
        new_store = dict(store)
        new_store["records"] = list(store["records"]) + [new_record]
        new_store["items"] = (list(store["items"])
                              + [{"kind": "record", "id": dec_id}])
        new_bytes = (json.dumps(new_store, ensure_ascii=False, indent=2)
                     + "\n").encode("utf-8")
        _atomic_write_bytes(json_target, new_bytes)
        # Post-write reread (DoD 4 caliber): re-parse the written store
        # with the same validator and confirm the record verbatim.
        reread = load_json_store(json_target)
        rerecord = next((r for r in reread["records"]
                         if r["id"] == dec_id), None)
        if rerecord is None or rerecord["cells"] != cells \
                or rerecord["row_raw"] != row_text:
            _refuse({
                "code": "manual_intervention",
                "detail": f"post-write reread: record {dec_id} (operation "
                          f"{op_id}) not found verbatim in {json_target}",
            })
        revision = len(_read_bytes(json_target))

        def record_op(operation_ledger):
            operation_ledger["operations"][op_id] = _ledger_entry(
                op_id, "decision-append", "", fingerprint, status="ok",
                revision=revision, now=now,
                authority={"state": authority["state"],
                           "epoch": authority["epoch"],
                           "generation": authority["generation"],
                           "backend": "json"})

        _ledger_transaction(governance_dir, record_op, timeout_seconds)
        try:
            projection = project_store_to_markdown(
                governance_dir, reason=f"decision-append {op_id}",
                timeout_seconds=timeout_seconds, json_lock_held=True)
        except (StoreError, OSError, ValueError,
                UnicodeDecodeError) as projection_error:
            # REVIEW-FEAT-061-CODE-R0 P2: the commit is real (store
            # written + reread + ledger).  EVERY projection failure class
            # — structured refusal, IO error, corrupt bytes — becomes a
            # persisted pending checkpoint surfaced in the payload; an
            # uncaught exception here would escape @_returns_payload and
            # break the "committed, projection pending, exit 0" promise
            # (C1-ARCH-06 已提交、投影待修复).
            checkpoint = write_projection_checkpoint(governance_dir, {
                "status": "pending",
                "reason": f"decision-append {op_id}",
                "last_error": (
                    projection_error.payload.get("detail")
                    if isinstance(projection_error, StoreError)
                    else repr(projection_error)),
                "attempts": 1,
            })
            projection = {"status": "pending", "checkpoint": checkpoint,
                          "md_digest": None}
        return _payload_with_projection(_ok_result(
            op_id, revision, detail=f"appended {dec_id} to {json_target}",
            row_id=dec_id, command="decision-append",
            idempotency_model=IDEMPOTENCY_MODEL), projection)


# ── agent-locks pipeline (acquire-pipeline schema reuse — B-3) ───────────────


def lock_entry_expired(entry, moment):
    """Whether a ``file_locks`` entry's ``locked_at + ttl_seconds`` has passed.

    FIX-709 G7: the ONE expiry judgment of the lock family — acquisition
    (``change_triage.acquire_dispatch_locks``), ``locks-amend``'s ``--add-file``
    takeover and Check 26 (``collaboration_checks``) all call this function;
    no second reading exists.

    Strictness direction: an entry whose ``locked_at`` or TTL cannot establish
    a positive expiry is NOT expired — ignorance never grants takeover.  This
    is enforced by TYPE before any parsing (review G7-F1): ``locked_at`` must
    be a plain non-empty string (a JSON number such as ``20200101`` is a
    compact date to Python 3.11's ``fromisoformat`` but not a lock timestamp;
    bool/list/dict/float are the same class of malformed input), and
    ``ttl_seconds`` must be a non-bool number (``true`` is not a 1-second
    lease).  A non-positive TTL is not an expiry either (the lock family only
    writes TTL >= 1; a hand-written 0/negative TTL is malformed, not stale),
    and an unparseable ``locked_at`` string is likewise not an expiry.

    Never raises: Windows raises ``OSError`` for some pre-1970 naive
    timestamps on ``.timestamp()`` — that (like any other unreadable shape)
    reports "not expired", never a crash in acquisition or Check 26.
    """
    locked_at = entry.get("locked_at")
    ttl = entry.get("ttl_seconds")
    if not isinstance(locked_at, str) or not locked_at:
        return False
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
        return False
    try:
        ttl_value = float(ttl)
    except (TypeError, ValueError, OverflowError):
        return False
    if ttl_value <= 0:
        return False
    try:
        locked = datetime.fromisoformat(locked_at.replace("Z", "+00:00"))
        return moment.timestamp() > locked.timestamp() + ttl_value
    except (ValueError, TypeError, OverflowError, OSError):
        return False


def reclaimed_expired_lock_warning(file_path, entry, successor, *,
                                   holder_has_active_entry, recovered=False):
    """The ONE takeover disclosure line (FIX-709 design 7.2 / review G5N).

    Shared by acquisition (``change_triage``) and ``locks-amend --add-file`` so
    both surfaces say the same thing, including the holder's two possible
    states: an ``active_tasks`` entry that is KEPT (it must release before it
    acquires again, M7.6a) or no entry to release in the first place.

    ``recovered`` (FIX-709 G7R2, review G7R-F1): the record was rebuilt from a
    pre-G7R operation's baseline/target snapshots, so the disclosure keeps the
    historical facts (holder, locked_at, ttl — from the baseline snapshot) and
    the holder's CURRENT active_tasks state separate, and does not claim an
    expiry reading the snapshots never recorded.
    """
    if recovered:
        holder_state = (
            "the previous holder currently has an active_tasks entry — it "
            "must run `locks-release` before acquiring again (M7.6a)"
            if holder_has_active_entry else
            "the previous holder currently has no active_tasks entry — "
            "nothing to release before it acquires again (M7.6a)")
        return (
            "reclaimed_expired_lock: file_locks[{0!r}] held by {1!r} "
            "(baseline snapshot: locked_at {2}, ttl {3}s) is now held by {4}"
            " — takeover recovered from the operation snapshots (the expiry "
            "record was not kept); {5}".format(
                file_path, entry.get("locked_by"), entry.get("locked_at"),
                entry.get("ttl_seconds"), successor, holder_state))
    return (
        "reclaimed_expired_lock: file_locks[{0!r}] held by {1!r} expired "
        "(locked_at {2}, ttl {3}s) — taken over by {4}; {5}".format(
            file_path, entry.get("locked_by"), entry.get("locked_at"),
            entry.get("ttl_seconds"), successor,
            "the previous holder's active_tasks entry is KEPT — it must run "
            "`locks-release` before acquiring again (M7.6a)"
            if holder_has_active_entry else
            "the previous holder has no active_tasks entry — nothing to "
            "release before it acquires again (M7.6a)"))


def _reclaimed_records_issue(records):
    """Local shape check for the optional ``reclaimed_expired`` ledger field
    (FIX-709 G7R2, review G7R-N2).  Returns an issue string or None; only
    this one additive field is judged, the rest of the ledger keeps its
    existing forward-compatible tolerance."""
    if records is None:
        return None
    if not isinstance(records, list):
        return ("reclaimed_expired must be a list of takeover records, got "
                + type(records).__name__)
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            return "reclaimed_expired[%d] must be an object" % index
        file_path = record.get("file")
        if not isinstance(file_path, str) or not file_path.strip():
            return ("reclaimed_expired[%d].file must be a non-empty string"
                    % index)
    return None


def _reclaimed_records_refusal(op_id, issue):
    """The ONE fail-closed refusal for a malformed ``reclaimed_expired`` field
    (FIX-709 G7R2 / G7R3, review G7R-N2 / G7R2-F1): shared by the pre-write
    check in ``_locks_execute`` and the check in ``_complete_pending`` so both
    return the same envelope and text."""
    return _error_result(
        op_id, "manual_intervention",
        "recorded reclaimed_expired takeover records are malformed ("
        + issue + ") — refusing to complete the pending operation; "
        "the ledger entry stays pending")


def _reclaimed_warnings(records, successor):
    """Disclosure lines rebuilt from the takeover records kept with the
    ledger operation (FIX-709 G7R / G7R2, review G7-F2 / G7R-F1): one per
    file, de-duplicated, so the first success receipt after a crash-resume
    still discloses.  Callers validate the shape first via
    :func:`_reclaimed_records_issue`."""
    warnings, seen = [], set()
    for record in records or ():
        file_path = record["file"]
        if file_path in seen:
            continue
        seen.add(file_path)
        warnings.append(reclaimed_expired_lock_warning(
            file_path, record, successor,
            holder_has_active_entry=bool(
                record.get("holder_has_active_entry")),
            recovered=bool(record.get("recovered"))))
    return warnings


def _recover_reclaimed_records(baseline_effects, pending_effects, task_id,
                               data):
    """Rebuild takeover records for a pre-G7R pending operation (FIX-709
    G7R2, review G7R-F1) from its still-registered baseline and target
    snapshots.

    A file counts only when the baseline snapshot shows it held by ANOTHER
    task and the target snapshot shows it held by ``task_id`` — a newly added
    file (no baseline entry) and a same-holder edit are never reported.  The
    historical facts come from the baseline snapshot; the holder's current
    active_tasks state comes from the live ``data`` read under the same
    target lock; ``recovered`` tells the disclosure formatter to keep the two
    separate.
    """
    if not isinstance(baseline_effects, dict) \
            or not isinstance(pending_effects, dict):
        return []
    before = baseline_effects.get("file_locks")
    after = pending_effects.get("file_locks")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    active_tasks = data.get("active_tasks") if isinstance(data, dict) else {}
    if not isinstance(active_tasks, dict):
        active_tasks = {}
    records = []
    for file_path in sorted(after):
        target = after.get(file_path)
        if not isinstance(target, dict) or target.get("locked_by") != task_id:
            continue
        base = before.get(file_path)
        if not isinstance(base, dict) or not base:
            continue  # newly added file (empty baseline entry) — not a takeover
        holder = base.get("locked_by")
        if not isinstance(holder, str) or not holder or holder == task_id:
            continue  # malformed baseline or same-holder edit
        records.append({
            "file": file_path,
            "locked_by": holder,
            "locked_at": base.get("locked_at"),
            "ttl_seconds": base.get("ttl_seconds"),
            "holder_has_active_entry": holder in active_tasks,
            "recovered": True,
        })
    return records


def _validate_locks_schema(data):
    """Mirror of the Check 26 validator — the same fields the acquire
    pipeline writes are the fields required here (no second schema)."""
    issues = []
    for task_id, entry in data["active_tasks"].items():
        if not isinstance(entry, dict):
            issues.append(f"active_tasks[{task_id}] must be a dict")
            continue
        for key in ("spawned_at", "coordinator_session", "target_files"):
            if key not in entry:
                issues.append(f"active_tasks[{task_id}] missing '{key}'")
        if "target_files" in entry and not isinstance(
                entry["target_files"], list):
            issues.append(
                f"active_tasks[{task_id}].target_files must be a list")
    for file_path, entry in data["file_locks"].items():
        if not isinstance(entry, dict):
            issues.append(f"file_locks[{file_path}] must be a dict")
            continue
        for key in ("locked_by", "locked_at", "ttl_seconds", "ttl_reason"):
            if key not in entry:
                issues.append(f"file_locks[{file_path}] missing '{key}'")
        if "locked_by" in entry and not (
                isinstance(entry["locked_by"], str)
                and entry["locked_by"].strip()):
            # FIX-709 G7R (review G7-N1): the holder field is a task-id
            # string; a list/dict/bool/empty shape is refused fail-closed on
            # the existing schema boundary instead of being hashed in a
            # membership test (or read as "no active holder").
            issues.append(
                f"file_locks[{file_path}].locked_by must be a non-empty "
                f"string")
        if "ttl_seconds" in entry and not isinstance(
                entry["ttl_seconds"], (int, float)):
            issues.append(
                f"file_locks[{file_path}].ttl_seconds must be a number")
        if "expected_new" in entry and not isinstance(
                entry["expected_new"], bool):
            issues.append(
                f"file_locks[{file_path}].expected_new must be a boolean")
    return issues


def locks_load(governance_dir, locks_path=None):
    """Load agent-locks.json with acquire-pipeline fail-closed sanity."""
    path = Path(locks_path) if locks_path is not None \
        else Path(governance_dir) / LOCKS_FILE_NAME
    raw = _read_bytes(path)
    if not raw.strip():
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} is empty — refusing fail-closed",
        })
    try:
        loaded = json.loads(_decode_utf8(path, raw))
    except ValueError as exc:
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} is not valid JSON ({exc}) — refusing to "
                      f"merge fail-closed; fix the file first",
        })
    if not isinstance(loaded, dict):
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} root must be a JSON object",
        })
    data = {"active_tasks": {}, "file_locks": {}}
    for key in ("active_tasks", "file_locks"):
        value = loaded.get(key, {})
        if not isinstance(value, dict):
            _refuse({
                "code": "manual_intervention",
                "detail": f"{path} '{key}' must be a JSON object",
            })
        data[key] = dict(value)
    issues = _validate_locks_schema(data)
    if issues:
        _refuse({
            "code": "manual_intervention",
            "detail": f"{path} violates the Check 26 schema: "
                      + "; ".join(issues),
        })
    return path, data


def _locks_common(task_id):
    task_id = _require_text("--task", task_id)
    if not _TASK_ID_RE.match(task_id):
        _refuse({
            "code": "schema_violation",
            "detail": f"task id {task_id!r} must match PREFIX-NNN",
        })
    return task_id


def _locks_ttl_args(ttl_seconds, extend_by, *, required):
    if ttl_seconds is not None and extend_by is not None:
        _refuse({
            "code": "schema_violation",
            "detail": "--ttl-seconds (absolute) and --extend-by (delta) "
                      "are mutually exclusive",
        })
    if required and ttl_seconds is None and extend_by is None:
        _refuse({
            "code": "schema_violation",
            "detail": "exactly one of --ttl-seconds (absolute) or "
                      "--extend-by (delta) is required",
        })
    if ttl_seconds is not None:
        _require_int("--ttl-seconds", ttl_seconds)
    if extend_by is not None:
        _require_int("--extend-by", extend_by)


def _snapshot_lock_fields(data, file_paths):
    snapshot = {}
    for file_path in file_paths:
        entry = data["file_locks"].get(file_path)
        if isinstance(entry, dict):
            snapshot[file_path] = {
                key: entry[key] for key in
                ("locked_by", "locked_at", "ttl_seconds", "ttl_reason",
                 "expected_new") if key in entry}
    return snapshot


def _state_matches(data, state) -> bool:
    """Effect-based world judgment: does the live locks data equal ``state``?

    An empty per-file snapshot means "file not locked" (the baseline of an
    amend --add-file, the target of a release); ``active_tasks`` list
    fields compare as lists.  A ``None`` active_tasks field is release's
    absence marker: the keyed entry must be GONE (extend/amend never
    record ``None``, so their recorded states are judged unchanged).
    """
    if not isinstance(state, dict) or not state:
        return False
    for file_path, fields in (state.get("file_locks") or {}).items():
        entry = data["file_locks"].get(file_path)
        if not fields:
            if entry is not None:
                return False
            continue
        if not isinstance(entry, dict):
            return False
        for key, value in fields.items():
            if entry.get(key) != value:
                return False
    for task_id, fields in (state.get("active_tasks") or {}).items():
        entry = data["active_tasks"].get(task_id)
        if fields is None:
            if entry is not None:
                return False
            continue
        if not isinstance(entry, dict):
            return False
        for key, value in fields.items():
            if list(entry.get(key, [])) != list(value):
                return False
    return True


def _dispatch_target_lock(governance_dir, timeout_seconds):
    """Refuse a missing locks file before creating the first writer artifact."""
    target = governance_dir / LOCKS_FILE_NAME
    try:
        target.stat()
    except FileNotFoundError:
        # An existing holder may be publishing the target. Preserve its normal
        # wait/retry path, and let the transaction read the world under the lock.
        if not os.path.lexists(_TargetLock.path_for(target)):
            _load_ledger(governance_dir)  # The existing ledger diagnosis has precedence.
            _read_bytes(target)  # Same refusal and root hint; a newly appeared target proceeds.
    except OSError:
        # Only definite absence takes the early path. Keep all other lock/read diagnostics.
        pass
    return _TargetLock(target, timeout_seconds)


def _locks_execute(governance_dir, op_id, fingerprint, task_id, mutator,
                   effects_of, *, command, now, timeout_seconds,
                   holds_lock=None, reclaimed_records=None):
    """Shared locks apply: world-judged resume → apply → verify → ok.

    The ledger records target AND baseline state; a re-run judges the world
    (never the log): world==target → complete; world==baseline (crash
    before apply) → re-apply the deterministic mutator and complete;
    anything else → manual_intervention.  No double-apply, no half state.

    ``holds_lock`` (locks-release, FIX-370): a predicate over the live
    data replacing the family default ownership guard for NEW operations —
    the guard still runs AFTER the replay/resume legs, so a replay of a
    completed release stays a success no-op.  ``None`` keeps the default:
    the task must hold an active_tasks entry.

    ``reclaimed_records`` (FIX-709 G7R, review G7-F2): the mutator appends
    one record per expired foreign lock it took over; the records are kept
    with the registered pending operation so the completion step (apply OR
    resume) can rebuild the disclosure even when the mutator does not run
    again.
    """
    ledger = _load_ledger(governance_dir)
    existing = ledger["operations"].get(op_id)
    path, data = locks_load(governance_dir)
    if existing is not None:
        decision = decide_operation_replay(
            existing.get("input_fingerprint"), fingerprint)
        if decision == "conflict":
            _refuse(_error_result(
                op_id, "operation_id_conflict",
                "operation id already recorded with a DIFFERENT payload — "
                "mint a new operation id",
                observed_revision=len(_read_bytes(path))))
        if existing.get("status") == "ok":
            return _replay_payload(existing)
        # FIX-709 G7R3 (review G7R2-F1): the registered optional record is
        # shape-checked HERE, before either pending-restore branch — the
        # baseline branch re-runs the mutator and ``_apply_locks`` writes the
        # locks file, so a completion-time-only check would report failure
        # after the lock had already changed hands.  Same validator and
        # refusal envelope as the completion step.
        issue = _reclaimed_records_issue(existing.get("reclaimed_expired"))
        if issue:
            _refuse(_reclaimed_records_refusal(op_id, issue))
        if _state_matches(data, existing.get("pending_effects")):
            resume_entry = existing
            if existing.get("reclaimed_expired") is None:
                # FIX-709 G7R2 (review G7R-F1): a pre-G7R pending entry that
                # already reached its target has no takeover record — rebuild
                # it from the still-registered snapshots and the live
                # active_tasks (read under this same target lock).  In-memory
                # copy only: no re-registration, no extra ledger write, and
                # the lock file (already at target) is not rewritten.
                recovered = _recover_reclaimed_records(
                    existing.get("baseline_effects"),
                    existing.get("pending_effects"), task_id, data)
                if recovered:
                    resume_entry = dict(
                        existing, reclaimed_expired=recovered)
            return _complete_pending(governance_dir, op_id, resume_entry,
                                     source="resume")
        if _state_matches(data, existing.get("baseline_effects")):
            error = mutator(data, task_id)
            if error:
                _refuse(_error_result(op_id, *error))
            apply_entry = existing
            if reclaimed_records and not existing.get("reclaimed_expired"):
                # A pending entry recorded before the takeover records
                # existed: carry the freshly re-derived records into the
                # completion step without re-registering the operation.
                apply_entry = dict(
                    existing, reclaimed_expired=list(reclaimed_records))
            return _apply_locks(
                governance_dir, path, data, op_id, apply_entry, now,
                timeout_seconds)
        _refuse(_error_result(
            op_id, "manual_intervention",
            "pending locks operation diverged from BOTH its recorded "
            "target and baseline state — re-judge manually (the ledger is "
            "never trusted over the world)"))

    if holds_lock is not None:
        if not holds_lock(data):
            _refuse(_error_result(
                op_id, "cross_record_violation",
                f"task {task_id} holds no dispatch lock (no active_tasks "
                f"entry, no file locks) — nothing to release"))
    elif task_id not in data["active_tasks"]:
        _refuse(_error_result(
            op_id, "cross_record_violation",
            f"task {task_id} holds no active dispatch lock — acquire "
            f"first (agent-locks-acquire)"))
    baseline = effects_of(data)
    error = mutator(data, task_id)
    if error:
        _refuse(_error_result(op_id, *error))
    issues = _validate_locks_schema(data)
    if issues:
        _refuse(_error_result(
            op_id, "schema_violation",
            "candidate agent-locks.json violates the Check 26 schema: "
            + "; ".join(issues)))
    target_state = effects_of(data)
    entry = _ledger_entry(
        op_id, command, task_id, fingerprint, status="pending",
        revision=None, now=now, pending_effects=target_state,
        baseline_effects=baseline)
    if reclaimed_records:
        entry["reclaimed_expired"] = list(reclaimed_records)

    def stage(operation_ledger):
        operation_ledger["operations"][op_id] = entry

    _ledger_transaction(governance_dir, stage, timeout_seconds)
    return _apply_locks(governance_dir, path, data, op_id, entry, now,
                        timeout_seconds)


def _apply_locks(governance_dir, path, data, op_id, entry, now,
                 timeout_seconds):
    payload = (json.dumps(data, ensure_ascii=False, indent=4)
               + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)
    reread = _read_bytes(path)
    try:
        final_data = json.loads(_decode_utf8(path, reread))
    except ValueError as exc:
        _refuse(_error_result(
            op_id, "manual_intervention",
            f"post-write reread failed: {path} is not valid JSON ({exc}) — "
            f"the pending ledger entry records the operation; re-run the "
            f"same command to resume (effect-based)"))
    final_issues = _validate_locks_schema(final_data)
    if final_issues:
        _refuse(_error_result(
            op_id, "manual_intervention",
            "post-write reread violates the Check 26 schema: "
            + "; ".join(final_issues)))
    return _complete_pending(governance_dir, op_id, entry,
                             source="apply", revision=len(reread),
                             now=now, timeout_seconds=timeout_seconds)


def _complete_pending(governance_dir, op_id, entry, *, source,
                      revision=None, now=None, timeout_seconds=10.0):
    if revision is None:
        revision = len(_read_bytes(
            Path(governance_dir) / LOCKS_FILE_NAME))
    now = now if now is not None else datetime.now()

    def complete(operation_ledger):
        stored = operation_ledger["operations"].get(op_id)
        released_files = None
        warnings = None
        if (stored is not None and stored.get("status") == "pending"
                and stored.get("command") == entry.get("command") == "locks-release"
                and stored.get("input_fingerprint") == entry["input_fingerprint"]):
            # Preserve the registered deletion evidence in the same replacement as OK.
            effects = stored.get("pending_effects")
            if isinstance(effects, dict) and isinstance(effects.get("file_locks"), dict):
                released_files = sorted(effects["file_locks"])
                stored["released_files"] = released_files
        if stored is None:
            stored = entry
            operation_ledger["operations"][op_id] = stored
        # FIX-709 G7R (review G7-F2): the takeover records kept with the
        # operation disclose on the FIRST successful completion — whether the
        # mutator ran in this call (apply) or the pending world was completed
        # directly (resume, where the local takeover list is empty).
        records = None
        for source in (stored, entry):
            if isinstance(source, dict) \
                    and source.get("reclaimed_expired") is not None:
                records = source.get("reclaimed_expired")
                break
        issue = _reclaimed_records_issue(records)
        if issue:
            # FIX-709 G7R2 (review G7R-N2): a damaged takeover record is NOT
            # silently "no takeover" — fail closed through the family
            # envelope; the ledger entry stays pending, locks untouched.
            _refuse(_reclaimed_records_refusal(op_id, issue))
        warnings = _reclaimed_warnings(
            records, stored.get("task_id") or entry.get("task_id"))
        stored["status"] = "ok"
        stored["result"]["execution"] = "succeeded"
        stored["result"]["new_revision"] = revision
        stored["pending_effects"] = None
        stored["baseline_effects"] = None
        stored["updated_at"] = now.replace(microsecond=0).isoformat()

        return released_files, warnings

    released_files, warnings = _ledger_transaction(
        governance_dir, complete, timeout_seconds)
    payload = _replay_payload(
        {"result": {"operation_id": op_id, "code": RESULT_OK,
                    "new_revision": revision, "observed_revision": None,
                    "execution": "succeeded", "detail": None}},
        source=source)
    if released_files is not None:
        payload["released_files"] = released_files
    if warnings:
        payload["warnings"] = warnings
    return payload


@_returns_payload
def locks_extend(*, task_id, files, ttl_seconds=None, extend_by=None,
                 reason, governance_dir, repo_root=None, operation_id=None,
                 now=None, timeout_seconds=10.0):
    """B-3: extend the TTL of existing file locks held by ``task_id``.

    The acquire pipeline's schema semantics are reused verbatim: the entry
    keeps ``locked_by`` / ``locked_at``; only ``ttl_seconds`` grows and
    ``ttl_reason`` records WHY (the 4 manual-append schema incidents of
    2026-09-19 are the incident class this command closes).
    """
    now = now if now is not None else datetime.now()
    op_id = require_operation_id("locks_extend", operation_id) \
        if operation_id else new_operation_id()
    SCHEMA_WINDOW.require_supported("locks_extend", SCHEMA_VERSION)
    task_id = _locks_common(task_id)
    _require_text("--reason", reason)
    _refuse_forbidden_characters("--reason", reason)
    _locks_ttl_args(ttl_seconds, extend_by, required=True)
    lock_files = sorted({_normalize_path(f) for f in (files or []) if f})
    if not lock_files:
        _refuse({
            "code": "schema_violation",
            "detail": "--files is required and must be non-empty",
        })
    governance_dir = Path(governance_dir)
    fingerprint = _fingerprint({
        "command": "locks-extend", "task": task_id, "files": lock_files,
        "ttl_seconds": ttl_seconds, "extend_by": extend_by, "reason": reason,
    })

    def mutate(data, owner):
        for file_path in lock_files:
            entry = data["file_locks"].get(file_path)
            if not isinstance(entry, dict):
                return ("cross_record_violation",
                        f"file {file_path} is not locked — nothing to "
                        f"extend")
            if entry.get("locked_by") != owner:
                return ("cross_record_violation",
                        f"file {file_path} is locked by "
                        f"{entry.get('locked_by')!r}, not {owner}")
            entry["ttl_seconds"] = (
                entry["ttl_seconds"] + extend_by
                if extend_by is not None else ttl_seconds)
            if entry["ttl_seconds"] <= 0:
                return ("schema_violation",
                        f"resulting ttl_seconds {entry['ttl_seconds']} for "
                        f"{file_path} is not positive")
            entry["ttl_reason"] = f"extend: {reason}"
        return None

    def effects_of(data):
        return {"file_locks": _snapshot_lock_fields(data, lock_files)}

    with _dispatch_target_lock(governance_dir, timeout_seconds):
        return _locks_execute(
            governance_dir, op_id, fingerprint, task_id, mutate, effects_of,
            command="locks-extend", now=now, timeout_seconds=timeout_seconds)


def _task_reference_entry(data, task_id):
    """The task's first own file-lock entry — TTL baseline for an add."""
    for entry in data["file_locks"].values():
        if isinstance(entry, dict) and entry.get("locked_by") == task_id:
            return entry
    return {"ttl_seconds": 14400}


_AMEND_TTL_SCOPE = "调档作用于该任务名下全部锁，理由随之改写"


@_returns_payload
def locks_amend(*, task_id, add_file=None, add_files=(), expected_new=False,
                ttl_seconds=None, extend_by=None, reason,
                governance_dir, repo_root=None, operation_id=None,
                now=None, timeout_seconds=10.0):
    """B-3: amend an existing dispatch lock — add a file or fix TTL fields.

    Each ``--add-file`` appends one target to the task's ``active_tasks``
    ``target_files``/``files`` lists AND writes a schema-correct
    ``file_locks`` entry (``locked_by``/``locked_at``/``ttl_seconds``/
    ``ttl_reason``, ``expected_new`` when declared) — the same shape the
    acquire pipeline writes, closing the hand-append incident class.

    FIX-709 G7: a target held by ANOTHER task follows the acquisition rule —
    an entry whose ``locked_at + ttl_seconds`` has passed is stale residue and
    is taken over (same target lock, same atomic write), disclosed on the
    receipt as ``reclaimed_expired_lock``; an unexpired one is refused as
    before (``cross_record_violation``, zero writes).
    """
    now = now if now is not None else datetime.now()
    op_id = require_operation_id("locks_amend", operation_id) \
        if operation_id else new_operation_id()
    SCHEMA_WINDOW.require_supported("locks_amend", SCHEMA_VERSION)
    task_id = _locks_common(task_id)
    _require_text("--reason", reason)
    _refuse_forbidden_characters("--reason", reason)
    raw_files = [add_files] if isinstance(add_files, (str, Path)) else list(add_files or ())
    if add_file:
        raw_files.append(add_file)
    if not raw_files and ttl_seconds is None and extend_by is None:
        _refuse({
            "code": "schema_violation",
            "detail": "nothing to amend — give --add-file and/or exactly "
                      "one of --ttl-seconds / --extend-by",
        })
    _locks_ttl_args(ttl_seconds, extend_by, required=False)
    if expected_new and not raw_files:
        _refuse({
            "code": "schema_violation",
            "detail": "--expected-new requires --add-file",
        })
    governance_dir = Path(governance_dir)
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    paths = set()
    for raw in raw_files:
        _refuse_forbidden_characters("--add-file", str(raw))
        path = _normalize_path(raw)
        if not path:
            _refuse({"code": "schema_violation", "detail": "--add-file requires a nonempty path"})
        paths.add(path)
    additions = sorted(paths)
    if not expected_new:
        missing = [path for path in additions if not (root / path).is_file()]
        if missing:
            label = "target" if len(missing) == 1 else "targets"
            verb = "does" if len(missing) == 1 else "do"
            _refuse({
                "code": "cross_record_violation",
                "detail": f"add-file {label} {', '.join(missing)} {verb} not exist — "
                          f"declare --expected-new for a to-be-created file "
                          f"(RISK-046 pre-write path rule)",
            })
    fingerprint = _fingerprint({
        "command": "locks-amend", "task": task_id, "add_files": additions,
        "expected_new": bool(expected_new), "ttl_seconds": ttl_seconds,
        "extend_by": extend_by, "reason": reason,
    })

    locked_at = now.replace(microsecond=0).isoformat()
    takeover_records = []

    def mutate(data, owner):
        active = data["active_tasks"][owner]
        del takeover_records[:]
        for normalized_add in additions:
            existing = data["file_locks"].get(normalized_add)
            takeover = False
            if isinstance(existing, dict) \
                    and existing.get("locked_by") != owner:
                if not lock_entry_expired(existing, now):
                    return ("cross_record_violation",
                            f"file {normalized_add} is already locked by "
                            f"{existing.get('locked_by')!r} — serialize per "
                            f"M7.6")
                # FIX-709 G7: the same takeover rule as acquisition — an
                # expired holder is stale residue, not a live lock; the entry
                # changes hands under the same target lock and is disclosed.
                # FIX-709 G7R (review G7-F2): the record is structured so the
                # pending operation keeps it and the completion step (apply or
                # resume) can rebuild the disclosure.
                takeover_records.append({
                    "file": normalized_add,
                    "locked_by": existing.get("locked_by"),
                    "locked_at": existing.get("locked_at"),
                    "ttl_seconds": existing.get("ttl_seconds"),
                    "holder_has_active_entry": (
                        existing.get("locked_by") in data["active_tasks"]),
                })
                takeover = True
            if not isinstance(existing, dict) or takeover:
                entry = {
                    "locked_by": owner,
                    "locked_at": locked_at,
                    "ttl_seconds": _task_reference_entry(data, owner)[
                        "ttl_seconds"],
                    "ttl_reason": reason,
                }
                if expected_new:
                    entry["expected_new"] = True
                data["file_locks"][normalized_add] = entry
            for key in ("target_files", "files"):
                listing = active.setdefault(key, [])
                if normalized_add not in listing:
                    listing.append(normalized_add)
        if ttl_seconds is not None or extend_by is not None:
            owned = [f for f, e in data["file_locks"].items()
                     if isinstance(e, dict) and e.get("locked_by") == owner]
            if not owned:
                return ("cross_record_violation",
                        f"task {owner} holds no file locks to retune")
            for file_path in owned:
                entry = data["file_locks"][file_path]
                entry["ttl_seconds"] = (
                    entry["ttl_seconds"] + extend_by
                    if extend_by is not None else ttl_seconds)
                if entry["ttl_seconds"] <= 0:
                    return ("schema_violation",
                            f"resulting ttl_seconds for {file_path} is not "
                            f"positive")
                entry["ttl_reason"] = f"amend: {reason}"
        return None

    def effects_of(data):
        affected = set(additions)
        if ttl_seconds is not None or extend_by is not None:
            affected.update(path for path, entry in data["file_locks"].items()
                            if isinstance(entry, dict) and entry.get("locked_by") == task_id)
        snapshot = _snapshot_lock_fields(data, affected)
        state = {"file_locks": {path: snapshot.get(path, {}) for path in sorted(affected)}}
        if additions:
            owner_entry = data["active_tasks"].get(task_id, {})
            state["active_tasks"] = {
                task_id: {key: list(owner_entry.get(key, []))
                          for key in ("target_files", "files")}}
        return state

    with _dispatch_target_lock(governance_dir, timeout_seconds):
        if additions and operation_id:
            prior = _load_ledger(governance_dir)["operations"].get(op_id)
            if (prior and prior.get("status") == "pending"
                    and prior.get("input_fingerprint") == fingerprint
                    and isinstance(prior.get("recorded_at"), str)):
                # Reapplying the registered baseline must reproduce the original lock timestamp.
                locked_at = prior["recorded_at"]
        payload = _locks_execute(
            governance_dir, op_id, fingerprint, task_id, mutate, effects_of,
            command="locks-amend", now=now, timeout_seconds=timeout_seconds,
            reclaimed_records=takeover_records)
        if not payload.get("error"):
            _, current = locks_load(governance_dir)
            held = sorted(path for path, entry in current["file_locks"].items()
                          if isinstance(entry, dict) and entry.get("locked_by") == task_id)
            payload.update(held_files=held, held_count=len(held))
            if ttl_seconds is not None or extend_by is not None:
                payload.update(ttl_scope=_AMEND_TTL_SCOPE, retuned_count=len(held))
        return payload


@_returns_payload
def locks_release(*, task_id, governance_dir, repo_root=None,
                  operation_id=None, now=None, timeout_seconds=10.0):
    """FIX-370 / version-plan 0.87.0 §5 B-10: release a task's dispatch
    locks — the task-anchored true deletion the family lacked.

    One atomic write removes the task's ``active_tasks`` entry AND every
    ``file_locks`` entry with ``locked_by == task_id``.  The governed
    pipeline records the pending ledger entry (target + baseline effects —
    the released file list with their prior fields) BEFORE the locks file
    is written back (B-10 先登记后删除), so a crash in between leaves the
    effect-based resume path, never a half state.  A re-run with the same
    ``operation_id`` after a completed release replays as a success no-op.

    Fail-closed: a task holding NEITHER an active_tasks entry NOR any file
    lock is refused with zero writes (nothing to release).  The
    orchestrator's shrink-locks step (TTL 收缩) semantics are deliberately
    untouched — this is deletion with audit, not shrinkage.
    """
    now = now if now is not None else datetime.now()
    op_id = require_operation_id("locks_release", operation_id) \
        if operation_id else new_operation_id()
    SCHEMA_WINDOW.require_supported("locks_release", SCHEMA_VERSION)
    task_id = _locks_common(task_id)
    governance_dir = Path(governance_dir)
    fingerprint = _fingerprint({
        "command": "locks-release", "task": task_id,
    })

    def holds_lock(data):
        if task_id in data["active_tasks"]:
            return True
        return any(isinstance(entry, dict)
                   and entry.get("locked_by") == task_id
                   for entry in data["file_locks"].values())

    def mutate(data, owner):
        data["active_tasks"].pop(owner, None)
        for file_path in [f for f, e in data["file_locks"].items()
                          if isinstance(e, dict)
                          and e.get("locked_by") == owner]:
            del data["file_locks"][file_path]
        return None

    owned_files = []

    def effects_of(data):
        if not owned_files:
            # first (baseline) call fixes the released file list; the
            # target call then snapshots the SAME keys — each now absent
            # (an empty snapshot means "not locked" per _state_matches)
            owned_files.extend(sorted(
                f for f, e in data["file_locks"].items()
                if isinstance(e, dict) and e.get("locked_by") == task_id))
        state = {"file_locks": {
            f: _snapshot_lock_fields(data, [f]).get(f, {})
            for f in owned_files}}
        entry = data["active_tasks"].get(task_id)
        if isinstance(entry, dict):
            state["active_tasks"] = {
                task_id: {key: list(entry.get(key, []))
                          for key in ("target_files", "files")}}
        else:
            state["active_tasks"] = {task_id: None}  # absence marker
        return state

    with _dispatch_target_lock(governance_dir, timeout_seconds):
        payload = _locks_execute(
            governance_dir, op_id, fingerprint, task_id, mutate, effects_of,
            command="locks-release", now=now, timeout_seconds=timeout_seconds,
            holds_lock=holds_lock)
        if not payload.get("error"):
            if payload["replay_source"] == "ledger":
                stored = _load_ledger(governance_dir)["operations"][op_id]
                # Historical successful releases may not have retained a file list.
                released = stored.get("released_files", [])
            else:
                released = payload.get("released_files", [])
            payload.update(released_files=released, released_count=len(released))
    return payload


# ── composition root (组合根装配 — module-owned, engine untouched) ───────────


def _split_cli_list(raw):
    """Split a CLI list on BOTH documented separators (``--files``): ``;``
    is normalized to ``,`` first (same convention as change_triage's
    ``_split``), then the result splits on the comma."""
    return [item.strip()
            for item in str(raw or "").replace(";", ",").split(",")
            if item.strip()]


def _split_refs_list(raw):
    """Split ``--refs`` on ``;`` ONLY — a ref value (e.g. a URL) may
    legitimately contain a comma, so the comma is never a ref separator."""
    return [item.strip() for item in str(raw or "").split(";")
            if item.strip()]


def _run(fn, kwargs):
    try:
        return fn(**kwargs)
    except StoreError as exc:
        return exc.payload
    except ContractViolation as exc:
        # FIX-375 边缘②: a malformed --operation-id (contracts face 1,
        # require_operation_id) raised ContractViolation straight through
        # the writers' @_returns_payload (which converts StoreError only)
        # and the CLI printed a bare traceback.  The dispatch face renders
        # the closed-code refusal instead — raw-dict shape, the same
        # convention as the writers' own _refuse({"code": "schema_violation",
        # ...}) refusals (WriterResult would re-validate operation_id, so
        # _error_result is unusable for a refusal about an INVALID id).
        # Library callers are NOT routed through here: a direct import
        # caller keeps the ContractViolation semantics unchanged.
        return {
            "code": "schema_violation",
            "detail": str(exc),
            "disposition": ERROR_CODE_DISPOSITIONS["schema_violation"],
            "error": True,
        }


def _emit(payload) -> int:
    """Print the JSON payload and translate ``error``/``disposition`` to
    the process exit code: 0 ok / 2 refusal / 3 retryable.

    FIX-379 item-3 (0.86.0 M-2 量测边缘观察 #3): this family's scale is
    THREE-valued by design — conflict-class results (revision_conflict,
    operation_id_conflict) and validation/manual refusals all share exit
    2 on purpose.  The FEAT-051 task_row_update family owns a six-value
    scale (3 validation / 4 conflict / 6 manual) whose disposition
    classes stay distinct at the process boundary; this FEAT-046 family's
    refusal GRANULARITY lives in the JSON ``code``/``disposition`` fields,
    which is what structured callers (the closure-chain CLI steps, the
    engine dispatch) consume.  Re-scaling here would be a behavior change
    for every caller migrated by FIX-375 to read exit codes (its
    canonical per-family table lives at the verify_workflow.py dispatch
    comment) — differences stay DOCUMENTED, not silently unified.
    """
    if payload.get("error"):
        # REL-108 S1a: this family's refusal shape keeps its boolean
        # ``error`` flag and ``detail`` string (re-typing ``error`` would
        # break every structured caller); the shared envelope members are
        # added from ONE table so the refusal still carries code + remedy.
        # A payload the table cannot describe (variable/unregistered code)
        # must NOT turn one refusal into a traceback: fall back to the
        # original output and keep the family's exit code.
        try:
            from cli_diagnostics import GOVERNANCE_STORE_REMEDY, envelope_fields
            message = payload.get("detail") or payload.get("error")
            for key, value in envelope_fields(
                    payload.get("code") or "command_refused", message,
                    remedy=GOVERNANCE_STORE_REMEDY).items():
                payload.setdefault(key, value)
        except Exception:
            pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if payload.get("error"):
        return 3 if payload.get("disposition") == "retryable" else 2
    return 0


def add_locks_extend_arguments(parser: argparse.ArgumentParser) -> None:
    """Module-owned option fact source for ``locks-extend`` (single
    definition shared by ``build_parser`` and the engine subparser —
    batch-2.0 wiring FEAT-055, FEAT-047 P2-1 caliber)."""
    parser.add_argument("--task", required=True)
    from cli_diagnostics import FILES_ARGUMENT_HELP
    parser.add_argument("--files", required=True, help=FILES_ARGUMENT_HELP)
    parser.add_argument("--ttl-seconds", type=int, default=None,
                        help="absolute new TTL value")
    parser.add_argument("--extend-by", type=int, default=None,
                        help="add seconds to the current TTL")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--operation-id", default="")
    parser.add_argument("--timeout", type=float, default=10.0)


def add_locks_amend_arguments(parser: argparse.ArgumentParser) -> None:
    """Option fact source for ``locks-amend`` (see
    :func:`add_locks_extend_arguments`)."""
    parser.add_argument("--task", required=True)
    parser.add_argument("--add-file", action="append", default=[],
                        help="每个 --add-file 只给一个仓库相对路径，多个路径重复给该选项")
    parser.add_argument("--expected-new", action="store_true")
    parser.add_argument("--ttl-seconds", type=int, default=None, help=_AMEND_TTL_SCOPE)
    parser.add_argument("--extend-by", type=int, default=None, help=_AMEND_TTL_SCOPE)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--operation-id", default="")
    parser.add_argument("--timeout", type=float, default=10.0)


def add_locks_release_arguments(parser: argparse.ArgumentParser) -> None:
    """Option fact source for ``locks-release`` (see
    :func:`add_locks_extend_arguments`)."""
    parser.add_argument("--task", required=True,
                        help="dispatch task whose locks are released")
    parser.add_argument("--operation-id", default="",
                        help="replay: a released task re-released with the "
                             "same operation id is a success no-op")
    parser.add_argument("--timeout", type=float, default=10.0)


def add_evidence_append_arguments(parser: argparse.ArgumentParser) -> None:
    """Option fact source for ``evidence-append`` (see
    :func:`add_locks_extend_arguments`)."""
    parser.add_argument("--task", required=True)
    parser.add_argument("--type", dest="evd_type", required=True)
    impact_labels = "、".join(label for label, _ in USER_IMPACT_SUBFIELD_RES)
    obtain_values = "、".join(VALID_OBTAIN_VALUES)
    parser.add_argument("--description", required=True,
                        help="description cell with 目标对齐： >= 30 chars. "
                             f"If a 用户影响： section is supplied, include {impact_labels}. 获得= accepts {obtain_values}.")
    parser.add_argument("--basis", required=True,
                        help="factual basis (after 事实依据：). With --review-record, pass one "
                             "结构化事实 object of actual commands here or in --description, "
                             f"for example {_REVIEW_COMMANDS_EXAMPLE}")
    parser.add_argument("--review-record", dest="review_records", action="append", default=[],
                        help="derive impact evidence from one formal review ID per option, for example "
                             f"{_REVIEW_RECORD_EXAMPLE} --review-record REVIEW-FIX-301-R1")
    parser.add_argument("--review-base", help="Git baseline (default HEAD for staged changes, parent for a commit)")
    parser.add_argument("--review-commit", help="full commit SHA; omit to use the staged tree")
    parser.add_argument("--artifacts", required=True,
                        help="artifacts cell (all 10 row cells must be non-empty)")
    parser.add_argument("--actor", default="governance-store")
    parser.add_argument("--date", default="")
    parser.add_argument("--gate", default="G11")
    parser.add_argument("--conclusion", default="✅ 完成")
    from cli_diagnostics import REF_ARGUMENT_METAVAR
    parser.add_argument("--refs", default="", metavar=REF_ARGUMENT_METAVAR,
                        help="Semicolon-separated typed evidence references "
                             "(e.g. repo_file:path/to/file; accepts KIND=VALUE too)")
    parser.add_argument("--operation-id", default="")
    parser.add_argument("--expected-revision", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--corrects", action="append", default=[],
                        help="one EVD-<n> id this row explicitly corrects "
                             "(FIX-665): the target must be a 10-column hot "
                             "row of the same task, selected by Check 17 and "
                             "currently FAILing a missing 用户影响 passage. "
                             "One --corrects per row; the relation rides the "
                             "machine marker tail (；corrects=EVD-<n>）")
    parser.add_argument("--path-trigger-id", dest="path_trigger_id", default="",
                        help="FIX-690: review-limit trigger id for "
                             "--type 换路径 (required for that type)")
    parser.add_argument("--path-trigger-review", dest="path_trigger_review",
                        default="",
                        help="FIX-690: REVIEW-<task>-R<n> the path answers "
                             "(required for --type 换路径)")
    parser.add_argument("--path-switch-type", dest="path_switch_type",
                        default="",
                        help="FIX-690: one switch-menu id (required for "
                             "--type 换路径)")
    parser.add_argument("--path-unresolved-findings",
                        dest="path_unresolved_findings", default="",
                        help="FIX-690: the unresolved findings carried into "
                             "the new approach (required for --type 换路径)")
    parser.add_argument("--path-line", dest="path_line", default="",
                        help="FIX-690: record_only or goal=<goal_id> "
                             "(required for --type 换路径)")
    parser.add_argument("--timeout", type=float, default=10.0)


def add_decision_append_arguments(parser: argparse.ArgumentParser) -> None:
    """Option fact source for ``decision-append`` (see
    :func:`add_locks_extend_arguments`)."""
    parser.add_argument("--decider", required=True)
    parser.add_argument("--content", required=True)
    parser.add_argument("--basis", default="")
    parser.add_argument("--date", default="")
    # FIX-463: optional premise declaration (the two flags travel together;
    # the writer validates enum + positive int before any byte is written).
    parser.add_argument("--premise-observable", default=None,
                        choices=["bypass_count", "recurrence_count",
                                 "red_ci_hours"],
                        help="declare the premise observable (FIX-463); "
                             "requires --premise-threshold")
    parser.add_argument("--premise-threshold", type=int, default=None,
                        help="collapse threshold (positive int) for the "
                             "declared observable")
    parser.add_argument("--operation-id", default="")
    parser.add_argument("--expected-revision", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=float, default=10.0)


def build_parser():
    """The module-owned composition root (see module docstring: the frozen
    engine dispatch face is not grown by a batch-1 implementation ticket)."""
    parser = argparse.ArgumentParser(
        prog="governance_store.py",
        description="FEAT-046 governed writer family (locks/evidence/"
                    "decision) — operation_id + atomic write + structured "
                    "results")
    parser.add_argument("--project-root", default=".",
                        help="Host project root (default: cwd); the "
                             "governance dir is <root>/.governance")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("locks-extend", help="extend file-lock TTLs")
    add_locks_extend_arguments(p)

    p = sub.add_parser("locks-amend", help="amend a dispatch lock")
    add_locks_amend_arguments(p)

    p = sub.add_parser(
        "locks-release",
        help="release a task's dispatch locks (active entry + file locks)")
    add_locks_release_arguments(p)

    p = sub.add_parser("evidence-append", help="append one EVD row")
    add_evidence_append_arguments(p)

    p = sub.add_parser("decision-append", help="append one DEC row")
    add_decision_append_arguments(p)
    return parser


COMMANDS = {
    "locks-extend": locks_extend,
    "locks-amend": locks_amend,
    "locks-release": locks_release,
    "evidence-append": evidence_append,
    "decision-append": decision_append,
}


def _configure_stdio() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — best-effort console hygiene
        pass


def _governance_dir_from(args) -> Path:
    """The governance dir for a parsed Namespace: the engine dispatch face
    reads the engine-resolved ``project_root``; the self-contained CLI reads
    its own ``--project-root`` (default cwd)."""
    return Path(getattr(args, "project_root", ".") or ".") \
        / GOVERNANCE_DIR_NAME


def cmd_locks_extend(args) -> int:
    """Engine dispatch face (batch-2.0 wiring, FEAT-055): consume the
    engine's parsed Namespace directly — no argv re-parse (FEAT-047 P2-1
    caliber)."""
    _configure_stdio()
    payload = _run(locks_extend, dict(
        task_id=args.task,
        files=_split_cli_list(args.files),
        ttl_seconds=args.ttl_seconds, extend_by=args.extend_by,
        reason=args.reason, governance_dir=_governance_dir_from(args),
        operation_id=args.operation_id or None,
        timeout_seconds=args.timeout))
    return _emit(payload)


def cmd_locks_amend(args) -> int:
    """Engine dispatch face (see :func:`cmd_locks_extend`)."""
    _configure_stdio()
    raw = args.add_file
    files = [raw] if isinstance(raw, str) else list(raw or ())
    governance_dir = _governance_dir_from(args)
    payload = _run(locks_amend, dict(
        task_id=args.task, add_files=[path for path in files if path],
        expected_new=args.expected_new,
        ttl_seconds=args.ttl_seconds, extend_by=args.extend_by,
        reason=args.reason, governance_dir=governance_dir, repo_root=governance_dir.parent,
        operation_id=args.operation_id or None,
        timeout_seconds=args.timeout))
    return _emit(payload)


def cmd_locks_release(args) -> int:
    """Engine dispatch face (see :func:`cmd_locks_extend`)."""
    _configure_stdio()
    payload = _run(locks_release, dict(
        task_id=args.task,
        governance_dir=_governance_dir_from(args),
        operation_id=args.operation_id or None,
        timeout_seconds=args.timeout))
    return _emit(payload)


def cmd_evidence_append(args) -> int:
    """Engine dispatch face (see :func:`cmd_locks_extend`)."""
    _configure_stdio()
    payload = _run(evidence_append, dict(
        task_id=args.task, evd_type=args.evd_type,
        description=args.description, basis=args.basis,
        artifacts=args.artifacts, actor=args.actor,
        date=args.date or None, gate=args.gate,
        conclusion=args.conclusion,
        review_records=getattr(args, "review_records", ()),
        review_base=getattr(args, "review_base", None), review_commit=getattr(args, "review_commit", None),
        refs=_split_refs_list(args.refs),
        repo_root=_governance_dir_from(args).parent,
        governance_dir=_governance_dir_from(args),
        operation_id=args.operation_id or None,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
        corrects=getattr(args, "corrects", ()),
        path_trigger_id=getattr(args, "path_trigger_id", ""),
        path_trigger_review=getattr(args, "path_trigger_review", ""),
        path_switch_type=getattr(args, "path_switch_type", ""),
        path_unresolved_findings=getattr(
            args, "path_unresolved_findings", ""),
        path_line=getattr(args, "path_line", ""),
        timeout_seconds=args.timeout))
    return _emit(payload)


def cmd_decision_append(args) -> int:
    """Engine dispatch face (see :func:`cmd_locks_extend`)."""
    _configure_stdio()
    payload = _run(decision_append, dict(
        decider=args.decider, content=args.content,
        basis=args.basis, date=args.date or None,
        governance_dir=_governance_dir_from(args),
        operation_id=args.operation_id or None,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
        timeout_seconds=args.timeout,
        premise_observable=getattr(args, "premise_observable", None),
        premise_threshold=getattr(args, "premise_threshold", None)))
    return _emit(payload)


_CLI_HANDLERS = {
    "locks-extend": cmd_locks_extend,
    "locks-amend": cmd_locks_amend,
    "locks-release": cmd_locks_release,
    "evidence-append": cmd_evidence_append,
    "decision-append": cmd_decision_append,
}


def main(argv=None) -> int:
    """CLI entry — JSON summary on stdout, exit 0 ok / 2 refusal / 3 retry.

    Exit-code rationale (FIX-379 item-3): this family collapses all
    refusal dispositions (validation / conflict / manual) onto exit 2 and
    keeps only the retryable split on 3 — the fine-grained closed code is
    always in the JSON payload.  The task_row_update family uses a
    six-value scale (2 usage / 3 validation / 4 conflict / 5 retryable /
    6 manual); per-family scales intentionally differ and are tabulated
    at the verify_workflow.py dispatch comment (FIX-375 F-2/F-3)."""
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return _CLI_HANDLERS[args.command](args)


if __name__ == "__main__":
    # decision_repository imports this module's StoreError. Keep that
    # exception identical to the class caught by the standalone writer.
    sys.modules.setdefault("governance_store", sys.modules[__name__])
    sys.exit(main())
