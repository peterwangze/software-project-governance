"""task-row-update — the single governed write path for plan-tracker task rows.

Batch-1 ticket 1 of version-plan-0.86.0 §2 (FEAT-051, formerly FEAT-042R —
the ``R`` suffix violated PREFIX-NNN so the number was re-sequenced).  This is
the termination surface of boundary-audit B-1: the recurring hand-edited row
incidents (3+1 confirmed during REL-082 planning, 7 by the end of the
planning session) are replaced by one CLI that is the *only* supported way to
flip a task row's state, machine-anchored by task id instead of a human
counting pipe characters.

Consumes the m0-r1 frozen contract (``infra/contracts.py``) **read-only**:
the seven TASK_STATES, the 11-edge TASK_TRANSITIONS table, the three-valued
operation-replay decision, the WriterRequest/WriterResult CAS shapes and the
closed error-code enum.  This module never mutates contract objects — pinned
by ``test_contract_objects_are_consumed_read_only``.

Design sources (quoted, not re-derived here):

  * arch round-2 §1 — the five-step write flow (LLM submits → CLI takes the
    short-term lock → re-read + re-validate (CAS / lock ownership / legality)
    → compute + atomic replace → release and return new revision + result
    code); CAS and the short-term lock are *combined*, not alternatives.
  * arch round-3 P1-1 — M0 freezes the cross-ticket interface, not the
    writer's internal details; per-writer calibration lives here.
  * evolution §4 — the nine-item machine-writer DoD this module implements.

Public entry points:

    main(argv)          CLI handler (self-contained; ``python task_row_update.py
                        ...`` works, and the dotted path ``task_row_update.main``
                        is the composition-root assembly point in the
                        governance_cost / bootstrap_aggregate pattern)
    cmd_task_row_update(args)
                        engine dispatch face (wired by the batch-2.0
                        integration slice, FEAT-055): consumes the engine's
                        parsed Namespace, no argv re-parse
    add_arguments(parser)
                        module-owned option fact source (single definition
                        shared by ``main`` and the engine subparser)
    execute_update(...) library entry (the five-step flow, returns WriterResult)
    inspect_target(...) read-only observation surface (CAS expectation source)

Registering the subcommand follows the engine-wires-dispatch-only pattern
(governance_cost, bootstrap_aggregate): this module contains zero ``import
verify_workflow`` (ArchGuard R2), is stdlib-only at import time plus the L0
``contracts`` leaf, and exposes a dotted-path handler a composition root can
assemble on demand.  The engine dispatch row itself lives outside this
ticket's frozen two-file surface and is wired by the batch-2.0 integration
slice (disclosed in the delivery report, never silently assumed).

operation_id scope declaration (P3 carry-over from FEAT-049 review R0 —
batch-2.0 obligation discharged here, in prose, because the frozen
WriterRequest shape cannot grow fields inside an implementation ticket):

  * **Generation scope: global** (contract face 1) — ids are minted via
    :func:`contracts.new_operation_id` (``op-`` + uuid4 hex); nothing here
    narrows or renames that form.
  * **Resolution scope: the target file's ledger.**  Replay/conflict
    adjudication consults the sidecar ledger bound to the file being written
    (``<target>.ops.jsonl``).  Under the "one canonical source per table —
    never dual masters" invariant (arch round-2 §6) the takeover range of
    0.86.0 is a single governed table with one ledger instance, so the
    per-file resolution scope is the *only* scope in which a retried
    operation can legitimately arrive.  A global cross-ledger duplicate index
    is deliberately out of scope here — it belongs to the batch-2.1 closure
    event-log slice, which already owns a durable operation journal.  A
    duplicate id arriving at a *different* ledger resolves to ``execute``
    there (each ledger only knows its own history); this boundary is
    disclosed rather than hidden.

schema_version carrier declaration (P3 carry-over — batch-2.0 obligation):

  The frozen WriterRequest has no ``schema_version`` field and this ticket
  must not grow contract shapes.  The carrier is therefore **CLI-side**:
  ``--schema-version`` (default 1) is validated against
  ``SCHEMA_VERSION_WINDOW`` (:class:`contracts.SchemaVersionWindow`) — a
  version outside ``[minimum, current]`` is refused with
  ``schema_version_unsupported`` (旧 CLI 遇新 schema 拒写), and the accepted
  value is stamped onto every receipt row in the ledger.  The record-family
  schema versioned here is "markdown pipe-table task row, status column =
  last cell, STATE_MARKERS vocabulary, v1".  If batch 2.0 needs the field on
  WriterRequest itself, that is a contract change (propose → re-baseline M0 →
  identify affected tickets → re-run acceptance), never an edit here.

Idempotency is effect-based (``contracts.IDEMPOTENCY_MODEL``): the ledger is
consulted for *adjudication*, but the world is re-read under the lock for
*truth*.  A retried operation whose receipt was lost (crash between the
atomic replace and the ledger append — the one effect-first window, disclosed
in ``RECOVERY`` below) is NOT silently re-executed: the state-level CAS sees
the row already at the target state and refuses with ``revision_conflict``,
pointing at the out-of-band reconciliation.  The log alone never decides what
happened.

Machine provenance marking (DoD 9): every flipped row carries its operation
id appended to the status cell (`` 〔op-<32hex>〕``), so the written line is
self-identifying on its face, and every write additionally produces a
structured receipt row in the ledger (task_id / operation_id / before-after
states / timestamp / row + file fingerprints) — the structural-join anchor.
Enforcement posture is **WARN** (this ticket only *produces* the credential;
the join/enforcement check surface is now consumed by the guard — FIX-581
比对面已由守卫消费).

Supported platforms for reliable persistence (DoD 3): Windows NTFS and
POSIX — temp file is created in the target's own directory (same volume, so
``os.replace`` is atomic there), UTF-8 **without** BOM, and the original
file's line-ending style (LF vs CRLF) is preserved byte-for-byte on every
untouched line.

Recovery (``RECOVERY``, DoD 6):

  * Before the atomic replace, any failure leaves the target file untouched
    and the temp file is removed in a ``finally`` block — no half-written
    target is ever observable, and stale ``*.tmp`` siblings from an earlier
    hard kill are swept at the start of the next run.
  * ``os.replace`` is the commit point.  After it, the target is complete.
  * The one effect-first window: crash after the replace but before the
    ledger append.  The world has the effect, the ledger lacks the receipt.
    Recovery is effect-based and manual-adjudicated, never automatic
    re-execution: retrying the same operation id hits the state-level CAS
    (row already at target) → ``revision_conflict`` with detail
    ``effect_present_without_receipt`` — reconcile the row content against
    the request fingerprint by hand, then record the adjudication.  This
    module deliberately does not auto-forge the missing receipt (a writer
    that fabricates its own audit trail is worse than an honest gap).
  * The lock file itself is left in place (loop_event_log precedent) to avoid
    a create/delete race; only its byte-range lease is transient.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

from contracts import (  # L0 — consumed read-only, frozen at revision m0-r1  # noqa: E402
    ERROR_CODE_DISPOSITIONS,
    EvidenceRef,
    RESULT_OK,
    SchemaVersionWindow,
    TASK_STATES,
    TASK_TRANSITIONS,
    WriterRequest,
    WriterResult,
    decide_operation_replay,
    new_operation_id,
    require_operation_id,
    require_task_transition,
)

__all__ = [
    "ANCHOR_ACTION",
    "DEFAULT_SCHEMA_VERSION",
    "REFRESH_ACTION",
    "SCHEMA_VERSION_WINDOW",
    "STATE_CANONICAL_MARKERS",
    "STALE_PROGRESS_PHRASES",
    "TASK_ROW_UPDATE_RESULT_CODES",
    "WRITER_ID",
    "ExitCode",
    "LockContention",
    "canonical_input_fingerprint",
    "build_candidate_row",
    "detect_row_state",
    "execute_anchor",
    "execute_refresh",
    "execute_update",
    "find_stale_progress_phrases",
    "inspect_target",
    "locate_task_row",
    "main",
    "refresh_candidate_row",
    "revision_of",
]


def __getattr__(name):
    """Lazy alias for the retired writer chain copy (REL-108 S23).

    The chain DATA now lives only in ``task_priority._WRITER_STATE_MARKER_CHAIN``.
    The historical name is still read by ``workflow_context_bindings`` (the
    workflow public export face), so it resolves to that one object on
    demand — deferred here so this module adds no module-level import
    (FEAT-134 cold-start budget) and holds no second copy.
    """
    if name == "_STATE_MARKER_CHAIN":
        from task_priority import _WRITER_STATE_MARKER_CHAIN
        return _WRITER_STATE_MARKER_CHAIN
    raise AttributeError(
        "module {0!r} has no attribute {1!r}".format(__name__, name))

WRITER_ID = "task_row_update/0.86.0-batch1"
"""Writer identity stamped on every receipt (machine-provenance anchor)."""

RECEIPT_RECORD_KIND = "task_row_update"
"""Ledger ``record_kind`` — the structural-join face is consumed by the guard
(FIX-581 比对面已由守卫消费)."""

SCHEMA_VERSION_WINDOW = SchemaVersionWindow(minimum=1, current=1)
"""Compatibility window over the record-family schema (face 4 carrier).

Record family v1 = markdown pipe-table task row, status column is the last
cell, STATE_MARKERS vocabulary.  Anything above ``current`` is refused (旧
CLI 遇新 schema 拒写); ``minimum`` only moves when v1 is genuinely retired.
"""

DEFAULT_SCHEMA_VERSION = SCHEMA_VERSION_WINDOW.current
"""Schema version assumed when the caller does not pass --schema-version."""

STATUS_CELL_OP_SUFFIX_PATTERN = re.compile(r"\s*〔op-[0-9a-f]{32}〕\s*$")
"""Machine-provenance suffix already present on a previously written row."""

_OP_ANCHOR_RE = re.compile(r"〔op-[0-9a-f]{32}〕")
"""Search-anywhere locator for the ops receipt anchor (FIX-394).

``STATUS_CELL_OP_SUFFIX_PATTERN`` is end-anchored (the flip path strips the
tail anchor before re-appending); live terminal rows may carry narrative
brackets AFTER the anchor (FEAT-061's 〔R0 …〕 group), so the refresh surface
locates the anchor anywhere inside the cell and never assumes it is last.
"""


def row_sha256(row_line: str) -> str:
    """Full-length sha256 of one task row, byte-for-byte as written.

    The receipt field ``row_after_sha256`` uses exactly this algorithm —
    un-stripped raw line, UTF-8, full 64-hex digest — and every same-
    algorithm call site in this module now goes through this one name
    (FIX-581): the write-after digest and the three write-before digests,
    plus the read-only ``inspect_target`` report. The guard consumes the
    SAME function for the receipt join, so the writer and the guard can
    never carry two digest shapes. The guard's reconciliation baseline
    digest (``write_guard_records._write_guard_row_digest``) is a
    stripped, truncated 128-bit value for state diffing only — never
    compared against a receipt.
    """
    return hashlib.sha256(row_line.encode("utf-8")).hexdigest()


def row_operation_id(status_cell: str) -> Optional[str]:
    """The operation id in the status cell's end-anchored ops receipt anchor.

    Consumes the writer's own ``STATUS_CELL_OP_SUFFIX_PATTERN`` only — no
    second anchor shape, and neither anchor regex gains a capture group.
    Returns the id without the surrounding ``〔〕`` (the same literal as the
    receipt ``operation_id``), or ``None`` when the cell does not END with
    an anchor: a narrative bracket after the anchor (FEAT-061) is
    deliberately not an end anchor, matching the write side's reading.
    """
    match = STATUS_CELL_OP_SUFFIX_PATTERN.search(status_cell or "")
    if match is None:
        return None
    anchor = match.group(0).strip()
    # Strip only the surrounding 〔 〕 — the id keeps its "op-" prefix, the
    # same literal the receipt's ``operation_id`` carries.
    return anchor[1:-1]


_OPEN_PAREN_CHARS = "(（"
_CLOSE_PAREN_CHARS = ")）"

REFRESH_ACTION = "suffix_refresh"
"""Receipt ``action`` discriminator for a FIX-394 suffix-alignment write.

Flip receipts carry no ``action`` key (existing ledger rows unchanged); a
refresh receipt is marked so the ops ledger can distinguish a state flip
from a terminal-row text alignment at a glance.
"""

# ── Stale progress-suffix vocabulary (FIX-394) ──────────────────────────────


STALE_PROGRESS_PHRASES: Tuple[Tuple[str, str], ...] = (
    # (word-form, the chain phase it narrates).
    ("已 lock 待派发", "committed"),
    ("审查中", "review"),
    ("待审查", "review"),
    ("已审查", "approved"),
    ("开发中", "dev"),
    ("收尾中", "dev"),
    ("进行中", "dev"),
)
"""Closed vocabulary of STALE mid-flight progress wording (FIX-394).

Facts, not guesses: the four live 0.88 wordings the 13 stale terminal rows
carry (「已 lock 待派发」×9、「审查中」REL-087、「开发中」REL-088、「收尾中」
REL-089) plus the chain phases' own word-forms a flip may leave behind
(「待审查/审查中」review、「已审查」approved、「进行中/开发中/收尾中」dev).

Semantic boundary (deliberate): terminal-state narrative words — 「已发布」
(REL-086's legitimate release narrative), 「已完成」, 「完成」, 「已交付」 —
are NEVER in this vocabulary; the refresh clears stale PROGRESS wording, it
does not erase legitimate history.  Bare English state tokens (``dev``/
``review``/…) are also deliberately excluded: no live row carries them, and
a free-text token scan is exactly the B-1 hazard this writer exists to
avoid.  Extending the vocabulary is a deliberate, test-pinned change.
"""

_STALE_PHRASE_RES: Tuple[Tuple[str, str, "re.Pattern[str]"], ...] = tuple(
    (phrase, phase, re.compile(r"[ ]*" + re.escape(phrase) + r"(?=[ ]|$)"))
    for phrase, phase in STALE_PROGRESS_PHRASES
)
"""Compiled per-phrase deleters: leading spaces + phrase, requiring a
trailing space or end-of-segment (so the separator AFTER the phrase
survives and neighbours never concatenate)."""

# ── Committed completion marker (FIX-422) ──────────────────────────────────


_COMMITTED_TOKEN_RE = re.compile(r"\bcommitted\b")
"""The committed state token (the marker chain's own word-form)."""


def _first_bare_committed_token(scan: str) -> Optional["re.Match[str]"]:
    """The first paren-free ``committed`` token NOT preceded by the ✅
    completion marker, or None (FIX-422).

    ``scan`` is the prefix of a status-cell core. Scope discipline
    matches the FIX-394 stale refresh exactly: tokens inside
    parenthetical narrative (``_paren_depth_before`` > 0) are NEVER
    re-rendered, so they are skipped here too. "Preceded" tolerates
    arbitrary whitespace between ✅ and the token: everything before the
    token is right-stripped and must END with the ✅ glyph — so both
    ``✅ committed`` and ``✅  committed`` count as marked, while
    ``🆕 committed`` / bare ``committed`` are the mis-rendered legacy
    shapes machine-written before the completion marker joined the
    canonical form (FIX-422).
    """
    for match in _COMMITTED_TOKEN_RE.finditer(scan):
        if _paren_depth_before(scan, match.start()) > 0:
            continue  # parenthetical narrative is never re-rendered
        if scan[:match.start()].rstrip().endswith("✅"):
            continue  # already carries the marker
        return match
    return None


def committed_completion_marker_missing(cell_core: str) -> bool:
    """FIX-422 read-only detection: does the committed token lack its ✅?

    Scope discipline identical to :func:`find_stale_progress_phrases`:
    the span BEFORE the ops anchor only, parenthetical narrative never
    consulted. Zero anchor → the whole core is the scan (same first-hop
    tolerance).
    """
    anchor = _OP_ANCHOR_RE.search(cell_core)
    scan = cell_core if anchor is None else cell_core[:anchor.start()]
    return _first_bare_committed_token(scan) is not None


def _restore_committed_completion_marker(
        core: str) -> Tuple[str, bool]:
    """FIX-422 re-render: prefix every bare paren-free ``committed``
    token with the canonical ✅ completion marker.

    Each bare token's span is re-rendered to the canonical family form —
    ``✅ committed`` — collapsing the whitespace run before the token to
    the canonical single separator (a token at the very start of the
    span takes the marker with no leading space, so cell padding never
    creeps). ALL bare paren-free tokens are restored in one pass, so the
    post-write self-check's missing detection can never disagree with
    the refresh's own output (a one-token-only restore would leave a
    pathological double-token cell permanently "misaligned"). Returns
    ``(core, restored)``; ``restored`` is False when every paren-free
    token already carries the marker (zero-change detection for the
    caller). Anchored at the SAME ops-anchor prefix boundary as the
    stale refresh, so the anchor and any post-anchor narrative are
    untouched; parenthetical narrative is skipped, never re-rendered.
    """
    anchor = _OP_ANCHOR_RE.search(core)
    if anchor is None:
        head, tail = core, ""
    else:
        head, tail = core[:anchor.start()], core[anchor.start():]
    spans = []
    for match in _COMMITTED_TOKEN_RE.finditer(head):
        if _paren_depth_before(head, match.start()) > 0:
            continue
        if head[:match.start()].rstrip().endswith("✅"):
            continue
        spans.append(match.span())
    if not spans:
        return core, False
    parts: List[str] = []
    cursor = 0
    for start, end in spans:
        between = head[cursor:start]
        if between.strip():
            parts.append(between.rstrip() + " ")
        # else: a whitespace-only run collapses into the single canonical
        # separator (or vanishes at the very start of the span).
        parts.append("✅ committed")
        cursor = end
    parts.append(head[cursor:])
    return "".join(parts) + tail, True

# ── Status-marker vocabulary (writer-owned calibration; M0 froze the state
#    enum, not the markdown word-forms this table maps them onto) ───────────


STATE_CANONICAL_MARKERS: Dict[str, str] = {
    "triaged": "triaged",
    "dev": "🔄 进行中",
    "review": "review",
    "approved": "approved",
    "completed": "✅ 完成",
    "committed": "✅ committed",
    "blocked": "⛔ BLOCKED",
}
"""Canonical word-form written when a row enters each state.

``dev``/``completed``/``blocked`` mirror the dominant word-forms already live
in the tracker's task table (``🔄 进行中`` / ``✅ 完成`` / ``⛔ BLOCKED``);
the remaining four have no established emoji form in the corpus, so they use
the plain state name rather than an invented decoration (WARN posture — the
structural join in batch 2.3 consumes receipts, not word-forms).

FIX-422 — ``committed`` renders WITH the ✅ completion marker
(``✅ committed``, the same family as ``✅ 完成``): committed is the
successor terminal of completed (contracts.TASK_TRANSITIONS' only
terminal state), but the pre-fix bare ``committed`` token carried no
completion word, so every downstream checker keyed on the ✅ completion
vocabulary (check_risk_mitigation_closure / Check 36
``_task_status_is_completed`` & kin) misread machine-written terminal
rows as unfinished (live proof: FEAT-084, row_sha256-verified writer
output, misjudged 2026-10-03). The detection chain is unchanged —
``\\bcommitted\\b`` matches the marked form and ``✅\\s*完成`` does not
match ``✅ committed`` (no 完成 glyph), so legacy bare-token rows keep
reading ``committed`` and the marked form reads the same state.
"""

ANCHOR_ACTION = "anchor"
"""Receipt ``action`` for a REL-108 S23 back-anchor write (not a flip)."""

ANCHOR_DECLARED_FROM = "handwritten"
"""Receipt ``declared_from`` for a back-anchored hand-written status cell."""

_HANDWRITTEN_REMEDY = (
    "a handwritten row with no machine-readable marker is declared with "
    "`task-row-update --task {0} --anchor --state <state> --basis <依据>` "
    "(REL-108 S23); a row that already reads a state updates through --to")

_ANCHOR_REMEDY = (
    " (remedy: this cell is an unanchored hand-written committed — "
    "re-anchor it with `task-row-update --task {0} --anchor --basis "
    "<basis>`; --state may be omitted (committed is recorded), and "
    "committed is terminal, so there is no --to step to take)")

# Detection is an *ordered, mutually-exclusive* chain over the status cell
# only (never the whole row — narrative cells legitimately contain words like
# "review"). REL-108 S23: the chain DATA now lives only in
# ``task_priority._WRITER_STATE_MARKER_CHAIN``; this module reads a cell
# through ``task_priority.read_task_state`` (function-local import — the
# cold-start import budget is pinned). The post-splice re-check still needs
# the span the detection matched, so the chain object itself is imported
# where that splice runs.

_TABLE_SEPARATOR_ROW = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_RECORD_FAMILY_ID_COLUMN = 2
_ID_FIRST_ID_COLUMN = 1
"""Visual ID columns of the two supported row shapes.

Record-family schema v1 puts the id in visual column 2 (``split("|")`` index
2 — the leading empty element occupies index 0). REL-108 S23 also anchors the
0.54-era ID-first task row, whose id is visual column 1; both shapes are the
ones ``task_priority.parse_task_dependencies`` reads.

Anchoring by the ID *column* — never by a free-text token scan — is the
mechanical form of the B-1 lesson: narrative and reference cells routinely
mention the same id (``TRIAGE-FEAT-049``, dependency lists like
``；FEAT-049``), and a whole-row match would let a *different* row's
reference hijack the flip. A row whose id sits elsewhere is simply not
anchored (cross_record_violation with that fact disclosed — extending the
family to other layouts is a deliberate schema change, not a fallback
guess).
"""


class LockContention(RuntimeError):
    """The short-term write lock could not be acquired within the budget.

    Never downgraded to an unlocked write: the READ→COMPARE→WRITE critical
    section of a state flip has no single-write-call backstop (unlike the
    loop event log's line append), so the write is refused as
    ``lock_contention`` (retryable) and the caller retries the SAME operation.
    """


# ── Revision (aggregate content version for the CAS face) ───────────────────


def revision_of(content: str) -> int:
    """Aggregate revision of a whole file's content (arch round-2 §1).

    The tracker is one shared file, so a per-task revision number cannot
    express concurrency; the round-2 remedy for shared files is "lock-
    protected re-read + an aggregate version".  The aggregate here is the
    leading 64 bits of the SHA-256 of the exact on-disk text — deterministic,
    dependency-free, and it changes whenever (and only when) any byte of the
    file changes, which is precisely the CAS semantics WriterRequest expects.
    """
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return int(digest[:16], 16)


def canonical_input_fingerprint(
    *,
    operation_id: str,
    task_id: str,
    from_state: str,
    to_state: str,
    reason: str,
    evidence_refs: Tuple[EvidenceRef, ...],
    schema_version: int,
    action: Optional[str] = None,
    anchor_for: Optional[str] = None,
) -> str:
    """SHA-256 of the writer's canonical normalized input (contract face 1).

    Deliberately covers only the *request semantics* (id, task, transition,
    reason, refs, schema version) — never the observed file content, so a
    genuine retry of the same request hashes identically even though the
    world moved underneath it (that divergence is what CAS adjudicates, not
    the fingerprint).

    ``action`` (FIX-394): ``None`` (a state flip) keeps the payload — and
    therefore every fingerprint already on record — byte-identical to the
    pre-FIX-394 form; a suffix refresh stamps ``action=REFRESH_ACTION`` so
    a flip and an alignment can never collide on the same operation id.
    """
    payload = {
        "operation_id": operation_id,
        "task_id": task_id,
        "from": from_state,
        "to": to_state,
        "reason": reason,
        "evidence_refs": [[ref.kind, ref.value] for ref in evidence_refs],
        "schema_version": schema_version,
        "record_kind": RECEIPT_RECORD_KIND,
    }
    if action is not None:
        payload["action"] = action
    if anchor_for is not None:
        payload["anchor_for"] = anchor_for
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── Row parsing / state detection (record-family schema v1) ─────────────────


def _status_cell(cells: List[str]) -> Optional[Tuple[int, str]]:
    """Return (index, text) of the status cell — the last non-empty cell."""
    for index in range(len(cells) - 1, -1, -1):
        text = cells[index].strip()
        if text:
            return index, text
    return None


def _status_cell_index(cells: List[str],
                       status_column: Optional[int] = None) -> Optional[int]:
    """Index of the status cell — the located column when known, else the
    parse source's no-column fallback: the last NON-empty cell.

    ``cells`` are the raw cells of the parse-source split
    (:func:`task_priority.split_row_raw` / ``_split_row``), so a column index
    from :func:`task_priority.task_row_layout` is used directly. A located
    column is authoritative even when the cell is empty (declared column);
    with no column the read must equal the parse source's fallback reading —
    otherwise a replay would report a fake two-sides mismatch (CR1-03/22).
    """
    if status_column is not None and 0 <= status_column < len(cells):
        return status_column
    for index in range(len(cells) - 1, -1, -1):
        if cells[index].strip():
            return index
    return None


def _raw_cells(line: str):
    """The parse-source raw split: ``(prefix, cells, suffix, trailing_pipe)``."""
    from task_priority import split_row_raw
    return split_row_raw(line)


def _join_row(parts, cells: List[str]) -> str:
    """Rejoin from the parse-source split, preserving the trailing-pipe shape.

    A row that had no trailing pipe stays without one — the writer's
    contract changes the status cell only; the presence of the row's final
    pipe is a byte outside the status cell (CR1-01).
    """
    prefix, _old_cells, suffix, trailing_pipe = parts
    return (prefix + "|" + "|".join(cells)
            + ("|" if trailing_pipe else "") + suffix)


def detect_row_state(line: str, *,
                     status_column: Optional[int] = None) -> Optional[str]:
    """Detect the governed task state of one table row.

    Scans **only the status cell** — the cell located by the single parse
    source (``status_column``: an index into the row's raw cells, from
    :func:`_locate_row_with_column` / ``task_priority.task_row_layout``) or,
    when the caller has no table context, the parse source's no-column
    fallback — the last NON-empty cell (same reading as the parser).
    Narrative text elsewhere in the row can never impersonate a state. The
    verdict is ``task_priority.read_task_state`` — the ONE state reader
    (REL-108 S23): anchored committed, the leading token, ✅, the active
    markers, the ordered word-form chain, or None (unknown).
    Separator/header rows report None.
    """
    stripped = line.strip()
    if not stripped.startswith("|") or _TABLE_SEPARATOR_ROW.match(stripped):
        return None
    cells = _raw_cells(line)[1]
    index = _status_cell_index(cells, status_column)
    if index is None:
        return None
    from task_priority import read_task_state
    return read_task_state(cells[index].strip())


def _locate_task_row_hits(text: str, task_id: str):
    """All parse-source task rows whose ID cell equals ``task_id``.

    The location source is the ONE table-recognition state machine
    (``task_priority.task_row_layout``): a row is a candidate only when it
    is a data row of a RECOGNIZED task table. The ID cell is the header-
    declared ID column for header-driven tables; an ID-first row shape
    (ID at cell 0) is anchored only inside a recognized ID-first table; the
    headerless/compact seven-column shape keeps its second-cell (index 1)
    fallback. A first-column ID row outside such a table is not a candidate
    at all — never a last-cell fallback.
    """
    from task_priority import task_row_layout
    layout = task_row_layout(text)
    lines = text.split("\n")
    hits: List[Tuple[int, str]] = []
    for index in sorted(layout):
        info = layout[index]
        line = lines[index]
        cells = _raw_cells(line)[1]
        id_column = 0 if info["id_first"] else 1
        if len(cells) <= id_column:
            continue
        if cells[id_column].strip().strip("*") == task_id:
            hits.append((index, line.rstrip("\r\n")))
    # Seven-column fallback (kept verbatim from the record-family v1
    # convention): a BARE storage fixture — no recognized table around it —
    # is still located by its compact 7-cell shape. This fallback is only
    # for the compact shape; a first-column-ID row never uses it (fence
    # four: the ID-first shape anchors only inside a recognized ID-first
    # table).
    for index, line in enumerate(lines):
        if index in layout:
            continue
        stripped = line.strip()
        if not stripped.startswith("|") or _TABLE_SEPARATOR_ROW.match(stripped):
            continue
        cells = _raw_cells(line)[1]
        if len(cells) != 7:
            continue
        if cells[1].strip().strip("*") == task_id:
            hits.append((index, line.rstrip("\r\n")))
    return hits


def locate_task_row(text: str, task_id: str) -> Tuple[int, str]:
    """Anchor the unique task row by its ID column — B-1 made mechanical.

    A row is a candidate iff it is a data row of a recognized task table and
    its ID cell equals ``task_id`` exactly.  Returns ``(0-based line index,
    line text with its original line ending stripped)``.  Zero matches or
    **more than one** match raise ``ValueError``: an unresolvable or
    ambiguous anchor is a cross-record violation (the writer refuses to
    guess which row the caller meant — that guess is exactly what the
    hand-edit incidents were).
    """
    hits = _locate_task_row_hits(text, task_id)
    if not hits:
        raise ValueError(
            "locate_task_row: no task row anchored for task_id={0!r} "
            "(cross_record_violation: the governed table contains no row "
            "whose ID column equals this id; ids mentioned in narrative or "
            "reference cells never anchor)".format(task_id))
    if len(hits) > 1:
        raise ValueError(
            "locate_task_row: ambiguous anchor for task_id={0!r} — {1} "
            "candidate rows at (0-based) lines {2}; refusing to guess "
            "(cross_record_violation: B-1 root cause made mechanical)".format(
                task_id, len(hits), [h[0] for h in hits]))
    index, line = hits[0]
    return index, line.rstrip("\r\n")


def _undeclared_status_refusal(task_id: str, column: int) -> str:
    """The refusal text for a no-declared-column write location."""
    return (
        "this row's table declares no status column (no header row, or a "
        "header without 状态), so the last non-empty cell (index {1}) is "
        "followed by an empty cell — refusing to guess which cell is the "
        "status cell (cross_record_violation); declare it (add the template "
        "header row above a headerless table, or a 状态 column to the "
        "existing header) and re-run task-row-update --task {0} --anchor "
        "--state <state> --basis <basis>, or write the status marker into "
        "the last cell by hand and re-run with --to".format(task_id, column))


def _width_mismatch_refusal(task_id: str, column: int, row_width: int) -> str:
    """The refusal text for a row that does not match its header's width."""
    return (
        "this row has {2} cells and so does not match its table header, "
        "which declares the status column; the last non-empty cell (index "
        "{1}) is followed by an empty cell and nothing is written "
        "(cross_record_violation); bring the row back to the header's "
        "width — delete an empty cell after the last pipe, escape a pipe "
        "inside a cell, or add the missing cells — then re-run the same "
        "command, e.g. task-row-update --task {0} --anchor --state "
        "<state> --basis <basis>; do not write the status marker into the "
        "trailing empty cell by hand: the reader would take that cell as "
        "the status and the header's status cell would keep its text".format(
            task_id, column, row_width))


def _locate_row_with_column(text: str, task_id: str):
    """``locate_task_row`` plus the status column of the single parse source.

    Returns ``(0-based line index, row text, status column or None)``. The
    column index is in the parse source's raw-cell convention (the one
    :func:`_status_cell_index`, :func:`build_candidate_row` and the splice
    code use), so it is passed to the reader and splicer unchanged. The
    column comes from ``task_priority.task_row_layout`` — the same
    table/header state machine that parses the row — so an ID-first row's
    状态 cell is spliced and read in place, not its 备注 cell.

    CR1-03/05/06: for a row WITHOUT a declared column (headerless table,
    bare fixture, or a width mismatch against the header) the located cell
    is the last NON-empty one; a WRITE may only land there when it is also
    the last cell. Otherwise the writer refuses to locate (``--anchor`` and
    ``--to`` alike, zero writes); matching the header's status column by
    index is not enough, because the extra cell may sit before the status
    cell as well as after it; a row that matches its header may have its
    declared status column mid-row.
    """
    index, line = locate_task_row(text, task_id)
    from task_priority import task_row_layout
    info = task_row_layout(text).get(index)
    cells = _raw_cells(line)[1]
    if info is None:
        # Bare storage fixture (no recognized table): no declared column —
        # the headerless rule keeps the last non-empty cell.
        column = None
        for candidate in range(len(cells) - 1, -1, -1):
            if cells[candidate].strip():
                column = candidate
                break
        if column is not None and column < len(cells) - 1:
            raise ValueError(_undeclared_status_refusal(task_id, column))
        return index, line, column
    column = info["status"]
    if column is None:
        return index, line, None
    if not info["declared"] and column < len(cells) - 1:
        if info["declared_status"] is None:
            raise ValueError(_undeclared_status_refusal(task_id, column))
        raise ValueError(_width_mismatch_refusal(task_id, column, len(cells)))
    return index, line, column


def _cell_parts(raw: str) -> Tuple[str, str, str]:
    """Split a raw table cell into ``(leading padding, core, trailing
    padding)`` — the P1-1 write-side discipline: detection reads the
    stripped core, writes splice into the raw cell so padding bytes never
    move."""
    lead = len(raw) - len(raw.lstrip())
    trail = len(raw) - len(raw.rstrip())
    core = raw[lead:len(raw) - trail]
    return raw[:lead], core, raw[len(raw) - trail:]


# ── Stale progress-suffix refresh core (FIX-394) ────────────────────────────


def _paren_depth_before(text: str, pos: int) -> int:
    """Parenthesis depth at ``pos`` — half/full-width pairs both count."""
    depth = 0
    for ch in text[:pos]:
        if ch in _OPEN_PAREN_CHARS:
            depth += 1
        elif ch in _CLOSE_PAREN_CHARS:
            if depth > 0:
                depth -= 1
    return depth


def _refresh_stale_phrases(
    text: str, to_state: str,
) -> Tuple[str, Tuple[str, ...]]:
    """Delete stale progress phrases from paren-free spans of ``text``.

    A terminal flip (``to_state == 'committed'``) clears EVERY stale
    progress phrase — a terminal row has no in-flight progress left; a
    non-terminal flip clears only phrases narrating a phase other than the
    target state, so the row's own phase wording (the narrative chain)
    survives.  Text inside parentheses — date/narrative brackets — is never
    touched, and deletion spans never merge neighbouring words (the
    deleter consumes the leading spaces and requires a trailing space or
    segment end, so the separator after the phrase survives).

    Returns ``(refreshed_text, removed_phrases)``; ``removed_phrases`` is
    empty when nothing matched (zero-change detection for the caller).
    """
    if to_state == "committed":
        deleters = _STALE_PHRASE_RES
    else:
        deleters = tuple(d for d in _STALE_PHRASE_RES if d[1] != to_state)
    matches = []  # (start, end, phrase) — phrase kept for the receipt face
    for phrase, _phase, rx in deleters:
        for match in rx.finditer(text):
            if _paren_depth_before(text, match.start()) == 0:
                matches.append((match.start(), match.end(), phrase))
    if not matches:
        return text, ()
    matches.sort(key=lambda m: (m[0], -m[1]))
    parts: List[str] = []
    removed: List[str] = []
    cursor = 0
    for start, end, phrase in matches:
        if start < cursor:  # shadowed by a longer prior match
            continue
        parts.append(text[cursor:start])
        cursor = end
        if phrase not in removed:
            removed.append(phrase)
    parts.append(text[cursor:])
    return "".join(parts), tuple(removed)


def find_stale_progress_phrases(
    cell_core: str, *, target_state: str,
) -> Tuple[str, ...]:
    """Read-only detection: which stale progress phrases does the cell
    carry (paren-free spans before the ops anchor only)?  Zero matches =
    the row is already aligned (the alignment surface's no-op criterion).
    """
    anchor = _OP_ANCHOR_RE.search(cell_core)
    scan = cell_core if anchor is None else cell_core[:anchor.start()]
    found: List[str] = []
    if target_state == "committed":
        deleters = _STALE_PHRASE_RES
    else:
        deleters = tuple(d for d in _STALE_PHRASE_RES
                         if d[1] != target_state)
    for phrase, _phase, rx in deleters:
        for match in rx.finditer(scan):
            if _paren_depth_before(scan, match.start()) == 0:
                found.append(phrase)
                break
    return tuple(found)


def _refresh_progress_prefix(
    core: str, to_state: str,
) -> Tuple[str, Tuple[str, ...]]:
    """Refresh the stale progress suffix of one status-cell core (FIX-394).

    Scope: BEFORE the ops anchor only.  The anchor itself and any narrative
    brackets after it (FEAT-061's 〔R0 …〕 group) pass through untouched; a
    first-hop flip (no anchor yet) treats the whole core as the prefix.
    Returns ``(refreshed_core, removed_phrases)``.
    """
    anchor = _OP_ANCHOR_RE.search(core)
    if anchor is None:
        return _refresh_stale_phrases(core, to_state)
    refreshed, removed = _refresh_stale_phrases(
        core[:anchor.start()], to_state)
    return refreshed + core[anchor.start():], removed


class _PostSpliceMismatch(ValueError):
    """The completed splice reads as a different state from its legal target."""


def build_candidate_row(
    line: str,
    *,
    from_state: str,
    to_state: str,
    operation_id: str,
    status_column: Optional[int] = None,
) -> str:
    """COMPUTE step: the flipped row (marker swap + provenance suffix).

    Only the status cell is touched: the detected ``from_state`` word-form is
    replaced by the canonical ``to_state`` marker, and the operation id is
    appended inside the status cell as ``〔op-<32hex>〕`` (DoD 9 — the written
    line identifies its writer on its face).  Every other character of the
    row — narrative, dates, evidence ids, escaped pipes, **and the cell's
    own padding whitespace** — is preserved byte-for-byte, so the row-level
    diff is minimal and joinable (P1-1, review-FEAT-051-CODE-R0: the
    detection helpers return a stripped cell for *reading*; every *write*
    below is spliced into the raw cell at computed offsets so padding
    whitespace survives untouched).

    Replacement is anchored, never guessed, and self-verifying:

      1. the canonical ``from_state`` marker is swapped verbatim when present
         (the dominant live word-forms, e.g. ``🔄 进行中`` → ``review``);
      2. otherwise, when the ``to_state`` canonical form is ALREADY in the
         cell, only the anchor is added — the written word is never doubled
         (``✅ committed（5f89a09）`` flips to committed without a second
         ``committed``);
      3. otherwise the exact span the ONE reader returned
         (:func:`task_priority.read_task_state_with_span`) is swapped,
         leaving the surrounding narrative intact;
      4. the candidate row is then re-checked through the SAME detection
         chain: it must resolve to ``to_state`` — any residual ``from_state``
         word-form (a second marker, a parenthetical echo) is an ambiguous
         splice and refuses fail-closed rather than writing a row the next
         reader cannot parse.
    """
    current = detect_row_state(line, status_column=status_column)
    if current is None:
        raise ValueError(
            "build_candidate_row: status cell of the anchored row does not "
            "match any known state marker (schema_violation: record-family "
            "v1 vocabulary; legacy/free-form rows need manual triage)")
    if current != from_state:
        raise ValueError(
            "build_candidate_row: row state {0!r} != requested from_state "
            "{1!r} (state-level CAS failure)".format(current, from_state))
    parts = _raw_cells(line)
    cells = parts[1]
    cell_index = _status_cell_index(cells, status_column)
    if cell_index is None:  # pragma: no cover - detect_row_state found a cell
        raise ValueError("build_candidate_row: status cell vanished")
    _lead, core, _trail = _cell_parts(cells[cell_index])
    replacement = STATE_CANONICAL_MARKERS[to_state]
    canonical = STATE_CANONICAL_MARKERS[from_state]
    if canonical in core:
        new_core = core.replace(canonical, replacement, 1)
    elif replacement in core:
        # CR0-07: the target's canonical form is already in the cell (e.g.
        # 「✅ committed（5f89a09）」 read as completed via ✅) — only the
        # anchor is added; the word is never doubled.
        new_core = core
    else:
        # Same-source splice: the ONE reader returns the span of the token
        # that decided the reading; the writer splices exactly that span.
        from task_priority import read_task_state_with_span
        _state, span = read_task_state_with_span(core)
        if span is None:  # pragma: no cover - detection just matched it
            raise ValueError(
                "build_candidate_row: detected marker for {0!r} vanished "
                "before the splice (schema_violation)".format(from_state))
        new_core = core[:span[0]] + replacement + core[span[1]:]
    # FIX-394: refresh the stale progress suffix as the new token lands —
    # a terminal flip leaves NO mid-flight wording behind; a non-terminal
    # flip keeps the row's own phase wording.  Runs BEFORE the post-splice
    # re-check so the chain re-reads the final candidate.
    new_core, _stale_removed = _refresh_progress_prefix(new_core, to_state)
    candidate_cells = list(cells)
    lead, _core, trail = _cell_parts(cells[cell_index])
    candidate_cells[cell_index] = lead + new_core + trail
    # Machine provenance BEFORE the re-check: the anchor is part of the row
    # that will be written, and rule (1) needs it — an anchored
    # 「✅ committed」 reads ``committed`` while the same cell without the
    # anchor reads ``completed`` (rule 2).  The re-check must judge the
    # final candidate, not a prefix of it.
    lead, core, trail = _cell_parts(candidate_cells[cell_index])
    base = STATUS_CELL_OP_SUFFIX_PATTERN.sub("", core).rstrip()
    candidate_cells[cell_index] = (
        lead + base + " 〔" + operation_id + "〕" + trail)
    candidate_line = _join_row(parts, candidate_cells)
    # Post-splice re-check through the SAME reader: the candidate must read
    # unambiguously as the target state (residual from-forms refuse).
    reread = detect_row_state(candidate_line, status_column=status_column)
    if reread != to_state:
        raise _PostSpliceMismatch(
            "build_candidate_row: post-splice re-check read {0!r}, expected "
            "{1!r} — ambiguous splice (a residual {2!r} word-form remains in "
            "the status cell); refusing to write a row the next reader "
            "cannot parse (schema_violation: reconcile by hand or extend "
            "the vocabulary deliberately)".format(reread, to_state,
                                                  from_state))
    return candidate_line


# ── Ledger (operation receipts — the structural-join anchor) ────────────────


def _ledger_path_for(target: Path) -> Path:
    return target.parent / (target.name + ".ops.jsonl")


def _read_receipts(ledger: Path, *, strict_read: bool = False) -> List[Dict[str, Any]]:
    """Parse receipt rows; torn/malformed lines are skipped (append-only
    reader precedent, loop_event_log口径). The activation census opts in
    to read errors so an unreadable existing ledger does not look empty."""
    if not strict_read and not ledger.is_file():
        return []
    try:
        text = ledger.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        if strict_read:
            raise
        return []
    return _receipt_rows(text)


def _receipt_rows(text: str) -> List[Dict[str, Any]]:
    receipts: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) \
                and row.get("record_kind") == RECEIPT_RECORD_KIND:
            receipts.append(row)
    return receipts


def _replayable_result_face(stored: Optional[Dict[str, Any]]) \
        -> Optional[Dict[str, Any]]:
    """Validate the stored receipt's writer_result face before a replay
    rebuild (P2-2, review-FEAT-051-CODE-R0).

    Returns the face dict when it can lawfully reconstruct a WriterResult
    (``code='ok'`` + a positive-int ``new_revision`` + a contract-legal
    ``execution``), otherwise ``None`` — the caller refuses with
    ``manual_intervention`` instead of tripping the frozen WriterResult
    constructor on a degenerate ledger row (hand-edited, older-format, or
    torn-then-partially-recovered receipt).
    """
    if not stored:
        return None
    prior = stored.get("writer_result")
    if not isinstance(prior, dict):
        return None
    revision = prior.get("new_revision")
    if (prior.get("code") != RESULT_OK
            or isinstance(revision, bool)
            or not isinstance(revision, int) or revision < 1
            or prior.get("execution") not in ("succeeded", "unknown")):
        return None
    return prior


def _append_receipt(ledger: Path, receipt: Dict[str, Any]) -> None:
    """Append one receipt as a single JSON line (UTF-8, LF-terminated).

    Called under the target's write lock, which serializes the composite
    action (atomic replace + ledger append) against all writers of the same
    target — the lock, not the ledger, is the mutual-exclusion surface.
    """
    ledger.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n"
    with open(ledger, "a", encoding="utf-8", newline="") as handle:
        handle.write(line)


# ── Short-term write lock (arch round-2 §1: CAS + lock combined) ────────────


def _write_lock(target: Path, *, attempts: int = 40, base_delay: float = 0.005):
    """Exclusive short-term lock over the target's read-compare-write section.

    Companion ``<target>.lock`` file, byte-0 lease: ``msvcrt.locking`` with
    bounded ``LK_NBLCK`` retry on Windows, ``fcntl.flock(LOCK_EX)`` on POSIX
    (the loop_event_log precedent).  **Fail-closed**: an exhausted budget
    raises :class:`LockContention` — this writer never degrades to an
    unlocked write, because a row flip has no line-append backstop to fall
    back on.
    """
    lock_path = Path(str(target) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        import msvcrt
        import time

        @contextlib.contextmanager
        def _win_lock():
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
            acquired = False
            try:
                for attempt in range(attempts):
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except OSError:
                        if attempt == attempts - 1:
                            break
                        time.sleep(base_delay * (1.4 ** min(attempt, 10)))
                if not acquired:
                    raise LockContention(
                        "write lock busy after {0} attempts: {1}".format(
                            attempts, lock_path))
                yield
            finally:
                if acquired:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                try:
                    os.close(fd)
                except OSError:
                    pass

        return _win_lock()

    try:
        import fcntl
    except ImportError:  # pragma: no cover - POSIX always has fcntl
        raise LockContention(
            "no fcntl available and platform is not Windows — refusing an "
            "unlocked write (fail-closed)")

    @contextlib.contextmanager
    def _posix_lock():
        handle = open(lock_path, "a+", encoding="utf-8")
        acquired = False
        try:
            # P3 (review-FEAT-051-CODE-R0): bounded non-blocking retry with
            # the same backoff curve as the Windows branch — no unbounded
            # blocking, a busy lock surfaces as LockContention (retryable).
            import time
            for attempt in range(attempts):
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX
                                | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if attempt == attempts - 1:
                        break
                    time.sleep(base_delay * (1.4 ** min(attempt, 10)))
            if not acquired:
                raise LockContention(
                    "write lock busy after {0} attempts: {1}".format(
                        attempts, lock_path))
            yield
        finally:
            if acquired:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            handle.close()

    return _posix_lock()


# ── Atomic persistence (DoD 3 — same-volume temp + atomic replace) ─────────


def _sweep_stale_temps(target: Path) -> None:
    """Remove ``<target>.*.tmp`` debris from an earlier hard kill (RECOVERY).

    Only exact-prefix siblings of THIS target are swept — never a directory
    walk, never another file's temp.
    """
    prefix = target.name + "."
    try:
        entries = list(target.parent.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith(prefix) and entry.name.endswith(".tmp"):
            try:
                entry.unlink()
            except OSError:
                pass  # a concurrent writer owns it; its own finally cleans up


def _atomic_write(target: Path, content: str) -> None:
    """Write ``content`` and atomically replace ``target`` (the commit point).

    UTF-8 without BOM; ``newline=""`` so the exact LF/CRLF bytes already
    present in ``content`` are preserved (no translation in either
    direction).  Temp lives in the target's directory (same filesystem →
    ``os.replace`` atomic).  Any failure before the replace removes the temp
    and re-raises; the target is never observed half-written.  After the
    replace the parent directory is fsync'd (P3, review-FEAT-051-CODE-R0):
    the durability nicety that persists the rename's directory entry on
    POSIX; on Windows/NTFS the attempt is best-effort (the journal handles
    metadata durability) and an unsupported directory fsync is swallowed.
    """
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=target.name + ".", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(target))
        try:
            dir_fd = os.open(str(target.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass  # best-effort durability (platform-dependent support)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _read_file_text(target: Path) -> str:
    """Read the target explicitly as UTF-8 (FIX-278 caliber: never a bare
    platform-decoded read). Raises OSError/UnicodeDecodeError to the caller,
    which maps them to manual/validation result codes."""
    with open(target, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


# ── The five-step write flow (arch round-2 §1) ──────────────────────────────


def _project_owner(target, project_root):
    """Resolve and validate the governance project that owns ``target``.

    Bare tables (no ``.governance`` ancestor and no explicit root) return
    None — storage fixtures keep the skip licence. An explicit/root-owned
    project must contain the target and match the discovered owner.
    """
    owner = next((parent.parent for parent in target.absolute().parents
                  if parent.name == ".governance"), None)
    project = project_root or owner
    if project is None:
        return None
    project = Path(project).resolve()
    if (not target.resolve().is_relative_to(project)
            or (owner is not None and owner.resolve() != project)):
        raise ValueError("target table is outside its governance project root")
    return project


def _runtime_lock(project, locks):
    """Take the flow-unit runtime's write lock into ``locks`` when present.

    Lock ORDER (the same order every writer uses): the runtime file lock is
    taken BEFORE the target lock, never after — a concurrent loop command
    and a row write can never deadlock on the pair.
    """
    from loop_workflow import runtime_path
    runtime = runtime_path(project)
    if runtime.is_file():
        locks.enter_context(_write_lock(runtime))


def _require_row_exit(target, task_id, to_state, project_root, locks=None):
    """Tie a terminal governance row to its own project and original exit receipt."""
    if to_state not in {"completed", "committed"}:
        return
    project = _project_owner(target, project_root)
    if project is None:
        return
    from checks.loop_receipts import require_task_exit
    if locks is not None:
        _runtime_lock(project, locks)
    require_task_exit(project, task_id)


def _require_all_row_units(target, task_id, project_root):
    """A shortcut needs strict K2 completion in addition to certified exits."""
    from change_triage import units_completed_task_ids
    from loop_workflow import _payload, runtime_path

    project = _project_owner(target, project_root)
    if project is None:
        raise ValueError("one-step completion needs a governance project and completed work units")
    units = _payload(runtime_path(project))["flow_units"]
    if task_id not in units_completed_task_ids(units):
        raise ValueError(f"{task_id}: one-step closure requires all registered work units to be completed")
    _require_row_exit(target, task_id, "completed", project)


def _completion_chain(state):
    path = ("triaged", "dev", "review", "approved", "completed")
    if state == "blocked":
        return ("blocked", *path[1:])
    if state not in path[:-1]:
        raise ValueError(f"task row state {state!r} cannot move to completed")
    return path[path.index(state):]


def _build_row_chain(row, chain, operation_id, column):
    for source, destination in zip(chain, chain[1:]):
        require_task_transition(source, destination)
        row = build_candidate_row(row, from_state=source, to_state=destination,
                                  operation_id=operation_id, status_column=column)
    return row


def _pending_row_intent(target):
    return target.with_name(target.name + ".row-mutation.pending.json")


def _pending_ledger_intent(ledger):
    return ledger.with_name(ledger.name + ".row-mutation.ledger-pending.json")


def _pending_archive_row_path(target):
    return target.parent / "archive" / "task-row-operations" / "pending.json"


def _require_no_pending_archive(target):
    target = target.resolve()
    if (target.name == "plan-tracker.md" and target.parent.name == ".governance"
            and os.path.lexists(_pending_archive_row_path(target))):
        from task_row_archive import require_no_pending
        require_no_pending(target.parent.parent)


def _canonical_receipt_ledger(target, ledger):
    """Resolve a shared ledger and exclude resources that cannot be a receipt log."""
    ledger = ledger.resolve()
    target_resolved = target.resolve()
    if (target_resolved in {ledger, ledger.with_name(ledger.name + ".lock"), _pending_ledger_intent(ledger)}
            or ledger.name == "flow-unit-runtime.json"
            or ledger.name.endswith((".lock", ".row-mutation.pending.json", ".row-mutation.ledger-pending.json"))):
        raise ValueError("task table, runtime, and receipt ledger must be distinct files")
    if ledger.is_file() and ledger.stat().st_nlink > 1:
        raise ValueError("the receipt ledger must not have hard-link aliases")
    return ledger


def _validate_ledger_role(ledger):
    """An existing task table is not a valid ledger, including crossed paths."""
    from task_priority import read_task_rows

    try:
        text = _read_file_text(ledger)
    except FileNotFoundError:
        return
    if "|" in text:
        tables = read_task_rows(text)
        if tables.headers or tables.rows:
            raise ValueError("a task table cannot be used as the receipt ledger")


def _check_pending_row(target, ledger_path, text, operation_id, fingerprint, *, write):
    try:
        _require_no_pending_archive(target)
    except (OSError, ValueError) as exc:
        return _validation_result(operation_id, "cross_record_violation", str(exc))
    ledger_path = ledger_path.resolve()
    if not (os.path.lexists(_pending_row_intent(target)) or
            os.path.lexists(_pending_ledger_intent(ledger_path))):
        return None
    from task_row_mutations import recover_pending

    return recover_pending(sys.modules[__name__], target=target, ledger=ledger_path, text=text,
                           operation_id=operation_id, fingerprint=fingerprint, write=write)


def _locked_replay(*, target, ledger_path, operation_id, fingerprint,
                   expected_revision, locks):
    """Hold canonical target and ledger locks across replay, CAS and commit.

    Returns ``(text, observed, result, ledger_path)``: ``result`` is None to proceed,
    otherwise it is the WriterResult the caller returns unchanged (lock
    contention, unreadable target, replay, operation-id conflict, revision
    conflict). The caller's runtime lock (when one applies) is already held
    OUTSIDE this helper — the writers' documented lock order.
    """
    try:
        ledger_path = _canonical_receipt_ledger(target, ledger_path)
        # Crossed table/ledger paths are invalid. Check before acquiring
        # either lock so two rejected callers cannot wait on each other's table.
        try:
            _validate_ledger_role(ledger_path)
        except UnicodeError:
            pass  # A concurrently appended ledger may contain a partial UTF-8 read.
        locks.enter_context(_write_lock(target.resolve()))
        locks.enter_context(_write_lock(ledger_path))
        _validate_ledger_role(ledger_path)
    except LockContention as exc:
        return "", 0, WriterResult(
            operation_id=operation_id, code="lock_contention",
            detail=str(exc)), ledger_path
    except (OSError, RuntimeError, ValueError) as exc:
        return "", 0, _validation_result(
            operation_id, "cross_record_violation", str(exc)), ledger_path
    # Step 3 re-reads the world UNDER the lock (the caller's pre-lock read
    # was advisory; this one is the truth the write is judged against).
    try:
        text = _read_file_text(target)
    except (OSError, UnicodeDecodeError) as exc:
        return "", 0, WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail="target unreadable under lock ({0}): {1}".format(
                type(exc).__name__, exc)), ledger_path
    if pending := _check_pending_row(target, ledger_path, text, operation_id, fingerprint, write=True):
        return "", 0, pending, ledger_path
    snapshot = _check_replay_and_revision(text, ledger_path, operation_id,
                                         fingerprint, expected_revision, target=target)
    return (*snapshot, ledger_path)


def _check_replay_and_revision(text, ledger_path, operation_id, fingerprint,
                               expected_revision, *, target=None):
    """Read the original receipt before judging CAS against this snapshot."""
    observed = revision_of(text)
    receipts = _read_receipts(ledger_path)
    matches = [r for r in receipts if r.get("operation_id") == operation_id]
    if len(matches) > 1:
        return "", 0, WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail=f"the receipt ledger contains duplicate entries for operation {operation_id}")
    stored = matches[0] if matches else None
    if stored and target is not None and stored.get("target_file"):
        if not isinstance(stored["target_file"], str):
            return "", 0, WriterResult(
                operation_id=operation_id, code="manual_intervention",
                detail=f"the receipt for operation {operation_id} has an invalid target file")
        stored_target = Path(stored["target_file"])
        legacy_default = (not stored_target.is_absolute() and stored_target.name == target.name
                          and ledger_path.resolve() == _ledger_path_for(target).resolve())
        if not legacy_default and stored_target.resolve() != target.resolve():
            return "", 0, WriterResult(
                operation_id=operation_id, code="operation_id_conflict", observed_revision=observed,
                detail=f"operation {operation_id} already belongs to a different task table")
    stored_fp = stored.get("input_fingerprint") if stored else None
    try:
        decision = decide_operation_replay(stored_fp, fingerprint)
    except ValueError as exc:
        return "", 0, _validation_result(
            operation_id, "schema_violation", str(exc))
    if decision == "replay":
        # Same id + same payload → return the ORIGINAL result; the world is
        # not touched a second time. A degenerate stored face degrades to a
        # manual refusal instead of tripping the frozen constructor.
        prior = _replayable_result_face(stored)
        if prior is None:
            return "", 0, WriterResult(
                operation_id=operation_id, code="manual_intervention",
                detail="stored receipt for operation {0} is degenerate "
                       "(missing or invalid writer_result face) — "
                       "adjudicate the ledger by hand; nothing was "
                       "re-executed or written".format(operation_id))
        return "", 0, WriterResult(
            operation_id=operation_id,
            code=RESULT_OK,
            new_revision=prior["new_revision"],
            observed_revision=prior.get("observed_revision"),
            execution=prior["execution"],
            detail="replay of operation {0} (original result returned, "
                   "nothing re-executed)".format(operation_id),
        )
    if decision == "conflict":
        return "", 0, WriterResult(
            operation_id=operation_id, code="operation_id_conflict",
            observed_revision=observed,
            detail="operation id {0} already recorded with a different "
                   "input fingerprint — mint a new operation id; a "
                   "stored result is never reused for a different "
                   "payload".format(operation_id),
        )
    if expected_revision is not None and observed != expected_revision:
        return "", 0, WriterResult(
            operation_id=operation_id, code="revision_conflict",
            observed_revision=observed,
            detail="content-level CAS: expected_revision {0} != "
                   "observed {1} — re-judge against the current file "
                   "(arch round-2 §1: a CAS conflict never auto-rebases)"
                   .format(expected_revision, observed))
    return text, observed, None


def _classify_anchor_cell(core, current, state, anchor_for, row_line, row_column,
                          operation_id):
    """Return the effective state, replacement body and witnessed failing edges."""
    if (current is None or current == "committed") and anchor_for is not None:
        raise ValueError("--anchor-for only applies to a readable row with a failing splice")
    if current is None:
        if state is None:
            raise ValueError(
                "the status cell carries no machine-readable marker — "
                "--anchor must declare a state: `--anchor --state <one of "
                "{0}> --basis <依据>` (REL-108 S23)".format(
                    "/".join(TASK_STATES)))
        return state, STATE_CANONICAL_MARKERS[state], {}
    if current == "committed":
        if _OP_ANCHOR_RE.search(core):
            raise ValueError(
                "the row already carries an ops receipt anchor "
                "〔op-<32hex>〕 — it was writer-written; no --anchor "
                "needed (use --to for a state change)")
        if state not in (None, "committed"):
            raise ValueError(
                "the status cell already reads 'committed'; --anchor only "
                "adds the missing anchor and never changes the written "
                "word — omit --state or pass committed, not {0!r}"
                .format(state))
        return "committed", core.rstrip(), {}

    successors = TASK_TRANSITIONS[current]
    if anchor_for is not None and anchor_for not in successors:
        raise ValueError(f"--anchor-for {anchor_for!r} is not a legal successor of {current!r}")
    failed = {}
    for successor in sorted(successors):
        try:
            build_candidate_row(row_line, from_state=current, to_state=successor,
                                operation_id=operation_id, status_column=row_column)
        except _PostSpliceMismatch as exc:
            failed[successor] = str(exc)
    if not failed or (anchor_for is not None and anchor_for not in failed):
        raise ValueError(f"the status cell already reads {current!r}; no --anchor needed "
                         "for a normally spliceable edge (use --to)")
    if state != current:
        raise ValueError(f"--anchor must preserve the current state: pass --state {current}")
    if anchor_for is None and len(failed) != len(successors):
        working = sorted(set(successors) - failed.keys())
        raise ValueError(f"ordinary --to works for {', '.join(working)}; "
                         f"name the blocked edge with --anchor-for {', '.join(failed)}")
    return current, STATE_CANONICAL_MARKERS[current], failed


def _commit_row_and_receipt(
    *,
    target: Path,
    text: str,
    row_index: int,
    row_line: Optional[str],
    candidate_row: str,
    receipt: Dict[str, Any],
    ledger_path: Path,
    operation_id: str,
    task_id: str,
    expected_state: str,
    extra_check=None,
    recoverable=False,
):
    """Splice, atomic write, receipt append, write-after re-read — shared.

    The three write functions differ only in how they COMPUTE the candidate
    and which receipt extras they record; the commit half is identical.
    Rejoin uses the parse source's line split (``text.split("\\n")``): a
    trailing ``\\r`` stays with the line, so CRLF files keep their bytes.
    ``extra_check`` (the refresh path's alignment invariants) receives the
    re-read row and column and returns an error detail or None.

    Returns ``(result, new_revision)``; a non-None result is the
    WriterResult the caller returns unchanged.
    """
    lines = text.split("\n")
    if row_line is None:
        # A creation inserts immediately after the active table's last line.
        # Preserve the previous line's ending, including a missing final LF.
        previous = lines[row_index - 1]
        ending = "\r" if previous.endswith("\r") else ""
        if row_index == len(lines):
            if len(lines) > 1 and lines[-2].endswith("\r"):
                lines[-1] += "\r"
            lines.append(candidate_row)
        else:
            lines.insert(row_index, candidate_row + ending)
    else:
        original = lines[row_index]
        ending = "\r" if original.endswith("\r") else ""
        content = original[:-1] if ending else original
        if content != row_line:
            return WriterResult(
                operation_id=operation_id, code="manual_intervention",
                detail="the anchored row changed between location and commit "
                       "(revision {0}) — adjudicate; nothing was written"
                       .format(revision_of(text))), 0
        lines[row_index] = candidate_row + ending
    new_text = "\n".join(lines)
    new_revision = revision_of(new_text)
    receipt = dict(receipt)
    receipt["revision_after"] = new_revision
    receipt["row_after_sha256"] = row_sha256(candidate_row)
    writer_result = dict(receipt.get("writer_result") or {})
    writer_result["new_revision"] = new_revision
    receipt["writer_result"] = writer_result
    _sweep_stale_temps(target)
    if recoverable:
        from task_row_mutations import commit_pending

        failure = commit_pending(sys.modules[__name__], target=target, ledger=ledger_path,
                                 before=text, after=new_text, receipt=receipt)
        return failure, new_revision
    try:
        _atomic_write(target, new_text)
    except OSError as exc:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail="atomic replace failed, target untouched ({0}): {1}"
                   .format(type(exc).__name__, exc)), 0
    # Receipt under the same lock: replace + ledger-append serialize as one
    # composite action against every writer of this target.
    try:
        _append_receipt(ledger_path, receipt)
    except OSError as exc:
        # Effect committed, receipt lost — the honest gap (RECOVERY).
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            execution="succeeded",
            detail="row committed (revision {0}) but receipt append "
                   "failed ({1}: {2}) — effect_present_without_receipt; "
                   "adjudicate before further writes".format(
                       new_revision, type(exc).__name__, exc)), new_revision
    # Write-after re-read self-check with the SAME parsing schema.
    try:
        reread = _read_file_text(target)
    except (OSError, UnicodeDecodeError) as exc:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            execution="succeeded",
            detail="committed (revision {0}) but post-write re-read "
                   "failed ({1}: {2}) — adjudicate".format(
                       new_revision, type(exc).__name__, exc)), new_revision
    if reread != new_text:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            execution="succeeded",
            detail="post-write self-check mismatch after committing "
                   "revision {0}: on-disk content differs from the "
                   "committed candidate — concurrent writer suspected; "
                   "adjudicate".format(new_revision)), new_revision
    try:
        _, reread_row, reread_column = _locate_row_with_column(
            reread, task_id)
        reread_state = detect_row_state(
            reread_row, status_column=reread_column)
    except ValueError:
        reread_state, reread_row, reread_column = None, "", None
    if reread_state != expected_state:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            execution="succeeded",
            detail="post-write self-check after committing revision "
                   "{0}: re-read row state {1!r} != target {2!r} — "
                   "adjudicate".format(new_revision, reread_state,
                                       expected_state)), new_revision
    if extra_check is not None:
        problem = extra_check(reread_row, reread_column)
        if problem:
            return WriterResult(
                operation_id=operation_id, code="manual_intervention",
                execution="succeeded",
                detail="post-write self-check after committing revision "
                       "{0}: {1}".format(new_revision, problem)), new_revision
    return None, new_revision


def execute_update(
    *,
    target: Path,
    task_id: str,
    from_state: Optional[str],
    to_state: str,
    reason: str,
    evidence_refs: Tuple[EvidenceRef, ...] = (),
    operation_id: Optional[str] = None,
    expected_revision: Optional[int] = None,
    schema_version: int = DEFAULT_SCHEMA_VERSION,
    ledger: Optional[Path] = None,
    project_root: Optional[Path] = None,
    now_fn=None,
) -> WriterResult:
    """One governed row flip: the five-step flow, returning a WriterResult.

    Step mapping (arch round-2 §1 → implementation):

      1. **LLM submits** — the caller supplied task id / transition intent /
         reason / typed evidence refs (validated into WriterRequest below).
      2. **CLI takes the short-term lock** — :func:`_write_lock` over the
         target; exhaustion raises :class:`LockContention` →
         ``lock_contention`` (retryable), never an unlocked write.
      3. **Re-read + re-validate** — under the lock: replay adjudication
         (ledger + fingerprint → execute/replay/conflict), transition
         legality (contract TASK_TRANSITIONS via
         :func:`contracts.require_task_transition`), row anchoring by id,
         state-level CAS (detected row state must equal ``from_state``) and
         the optional content-level CAS (``expected_revision`` against the
         freshly observed aggregate revision).
      4. **Compute + atomic replace** — :func:`build_candidate_row` (marker
         swap + provenance suffix), full-content reassembly preserving every
         other byte and the file's line-ending style, then
         :func:`_atomic_write` (commit point).
      5. **Release + return new revision + result code** — receipt appended
         to the ledger under the same lock, write-after re-read self-check
         against the same parsing schema, lock released, WriterResult
         (``ok``, new aggregate revision, execution ``succeeded``).

    Fails closed before any external action on validation/conflict/retryable
    codes (``execution`` stays ``None`` per the frozen WriterResult law);
    ``manual_intervention`` is reserved for post-commit I/O damage where the
    world already changed.
    """
    if now_fn is None:
        def now_fn():
            return datetime.now(timezone.utc)

    ledger_path = ledger if ledger is not None else _ledger_path_for(target)

    # P2-1 (review-FEAT-051-CODE-R0): a malformed caller-supplied operation
    # id is refused as a structured schema violation BEFORE anything else —
    # a WriterResult cannot legally carry the malformed id either (the
    # contract validates that face too), so the refusal travels under a
    # freshly minted id with the contract's reason verbatim in the detail.
    if operation_id is not None:
        try:
            require_operation_id("operation_id", operation_id)
        except ValueError as exc:
            return WriterResult(
                operation_id=new_operation_id(),
                code="schema_violation",
                detail="malformed operation id refused (pass --operation-id "
                       "as 'op-' + 32 hex, or omit it to mint one): {0}"
                       .format(exc))

    # Pre-lock fail-fast on pure contract checks (no world state consulted):
    # argument schema, transition legality, replay-decision viability.
    if failure := _validate_receipt_text("--reason", reason, evidence_refs, operation_id):
        return failure
    task_id = task_id.strip()
    if not task_id:
        return _validation_result(
            operation_id, "schema_violation", "task_id must be non-empty")
    one_step = from_state is None and to_state == "completed"
    if not one_step and from_state not in TASK_STATES:
        return _validation_result(
            operation_id, "schema_violation",
            "from_state {0!r} not in TASK_STATES {1}".format(
                from_state, TASK_STATES))
    if to_state not in TASK_STATES:
        return _validation_result(
            operation_id, "schema_violation",
            "to_state {0!r} not in TASK_STATES {1}".format(
                to_state, TASK_STATES))
    try:
        if not one_step:
            require_task_transition(from_state, to_state)
    except ValueError as exc:
        detail = str(exc)
        if from_state == "committed":
            detail += _ANCHOR_REMEDY.format(task_id)
        return _validation_result(
            operation_id, "illegal_transition", detail)
    if not SCHEMA_VERSION_WINDOW.supports(schema_version):
        return _validation_result(
            operation_id, "schema_version_unsupported",
            "schema version {0} outside supported window {1}-{2} "
            "(record family: markdown task-row table v1)".format(
                schema_version,
                SCHEMA_VERSION_WINDOW.minimum,
                SCHEMA_VERSION_WINDOW.current))
    if operation_id is None:
        operation_id = new_operation_id()
    fingerprint = canonical_input_fingerprint(
        operation_id=operation_id,
        task_id=task_id,
        from_state=from_state or "",
        to_state=to_state,
        reason=reason,
        evidence_refs=evidence_refs,
        schema_version=schema_version,
        action="complete_chain" if one_step else None,
    )
    try:
        # WriterRequest construction is itself a fail-closed contract gate
        # (shapes, enums, id/fingerprint forms) — consumed read-only.
        request = WriterRequest(
            task_id=task_id,
            expected_revision=expected_revision if expected_revision is not None else 1,
            target_state=to_state,
            operation_id=operation_id,
            input_fingerprint=fingerprint,
            evidence_refs=evidence_refs,
        )
    except ValueError as exc:
        return _validation_result(operation_id, "schema_violation", str(exc))

    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        return _validation_result(
            operation_id, "cross_record_violation",
            "target file not found: {0}".format(target))
    except (OSError, UnicodeDecodeError) as exc:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail="target unreadable ({0}): {1}".format(
                type(exc).__name__, exc))

    with contextlib.ExitStack() as locks:
        try:
            if one_step:
                project = _project_owner(target, project_root)
                if project is not None:
                    _runtime_lock(project, locks)
            else:
                _require_row_exit(target, task_id, to_state, project_root, locks)
        except LockContention as exc:
            return WriterResult(operation_id=operation_id, code="lock_contention", detail=str(exc))
        except (OSError, ValueError) as exc:
            return _validation_result(operation_id, "cross_record_violation", str(exc))
        text, observed, failure, ledger_path = _locked_replay(
            target=target, ledger_path=ledger_path,
            operation_id=operation_id, fingerprint=fingerprint,
            expected_revision=expected_revision, locks=locks)
        if failure is not None:
            return failure

        try:
            if one_step:
                _require_all_row_units(target, task_id, project_root)
            row_index, row_line, row_column = _locate_row_with_column(
                text, task_id)
        except ValueError as exc:
            return _validation_result(
                operation_id, "cross_record_violation", str(exc))
        current = detect_row_state(row_line, status_column=row_column)
        if current is None:
            return _validation_result(
                operation_id, "schema_violation",
                "anchored row's status cell matches no known state marker "
                "(record-family v1; legacy rows need manual triage); "
                + _HANDWRITTEN_REMEDY.format(task_id))
        if (current == to_state if one_step else current != from_state):
            detail = ("state-level CAS: row is {0!r}, request expects "
                      "{1!r}".format(current, from_state))
            if current == to_state:
                detail += (
                    "; target state already reached with no receipt on "
                    "record (effect_present_without_receipt — effect-based "
                    "reconciliation required: verify the row against the "
                    "request fingerprint, then adjudicate; never "
                    "auto-re-execute)")
            if current == "committed":
                detail += _ANCHOR_REMEDY.format(task_id)
            return WriterResult(
                operation_id=operation_id, code="revision_conflict",
                observed_revision=observed, detail=detail)

        # Step 4: compute the candidate, then atomically commit it.
        try:
            chain = _completion_chain(current) if one_step else (from_state, to_state)
            candidate_row = _build_row_chain(row_line, chain, operation_id, row_column)
        except ValueError as exc:
            return _validation_result(operation_id, "schema_violation",
                                      str(exc))
        cells = _raw_cells(row_line)[1]
        cell_index = _status_cell_index(cells, row_column)
        status_cell_before = (
            _cell_parts(cells[cell_index])[1]
            if cell_index is not None else "")
        timestamp = now_fn().isoformat()
        receipt = {
            "record_kind": RECEIPT_RECORD_KIND,
            "schema_version": schema_version,
            "writer": WRITER_ID,
            "operation_id": operation_id,
            "task_id": task_id,
            "from_state": chain[0],
            "to_state": to_state,
            "reason": reason,
            "timestamp": timestamp,
            "target_file": str(target.resolve()),
            "revision_before": observed,
            "status_cell_before": status_cell_before,
            "row_before_sha256": row_sha256(row_line),
            "input_fingerprint": fingerprint,
            "evidence_refs": [
                {"kind": ref.kind, "value": ref.value,
                 "validation": ref.validation}
                for ref in request.evidence_refs
            ],
            "writer_result": {
                "code": RESULT_OK,
                "observed_revision": None,
                "execution": "succeeded",
            },
            "enforcement": "WARN",
        }
        if one_step:
            receipt.update(action="complete_chain", transition_chain=list(chain))
        failure, new_revision = _commit_row_and_receipt(
            target=target, text=text, row_index=row_index,
            row_line=row_line, candidate_row=candidate_row,
            receipt=receipt, ledger_path=ledger_path,
            operation_id=operation_id, task_id=task_id,
            expected_state=to_state, recoverable=one_step)
        if failure is not None:
            return failure

        return WriterResult(
            operation_id=operation_id, code=RESULT_OK,
            new_revision=new_revision, execution="succeeded",
            detail="row {0}: {1} -> {2} (receipt {3})".format(
                task_id, chain[0], to_state, operation_id),
        )


def _require_anchor_machine_facts(*, target: Path, task_id: str,
                                  state: str,
                                  project_root: Optional[Path],
                                  independent_archive: bool = False) -> None:
    """Declaring completed/committed needs REL-108 §K2 rule two machine facts.

    Registered units use the ordinary certified-exit gate. Without units, the
    original two handwritten classes retain their legacy completion reader.
    A readable cell being repaired needs an independent archive fact, since
    the hot table can already report that very row as completed. Bare storage
    fixtures without a governance owner retain the existing exemption.
    """
    if state not in {"completed", "committed"}:
        return
    project = _project_owner(target, project_root)
    if project is None:
        return
    from loop_workflow import _payload, runtime_path
    units = [unit for unit in _payload(runtime_path(project)).get(
                 "flow_units", [])
             if unit.get("task_id") == task_id]
    if units:
        from checks.loop_receipts import require_task_exit
        try:
            require_task_exit(project, task_id)
        except ValueError as exc:
            raise ValueError(
                "{0} (REL-108 S9b: close the unit's gate chain through a "
                "certified exit, then retry the declaration)".format(exc))
        return
    governance = project / ".governance"
    if independent_archive:
        # A readable completed cell can appear in the hot source itself.
        from task_priority import read_archive_index_completed_ids
        if task_id in read_archive_index_completed_ids(governance):
            return
        from governance_archive_data import GovernanceDataSource
        proven = any(entry["id"] == task_id and entry["source"] == "archive"
                     for entry in GovernanceDataSource(governance).get_all_completed_task_entries())
    else:
        from change_triage import _archive_completed_ids
        proven = task_id in _archive_completed_ids(governance)
    if not proven:
        raise ValueError(
            "{0}: declaring {1} needs machine facts — no flow unit owns this "
            "ticket and neither archive reader proves it completed (REL-108 "
            "§K2 rule two); close the work unit through the S9b path "
            "(`loop start --unit {0} --tier inner --goal <goal> "
            "--acceptance <criterion>` → certified gate exit) and retry"
            .format(task_id, state))


def _anchor_receipt(*, schema_version: int, operation_id: str, task_id: str,
                    basis: str, current: Optional[str], effective: str,
                    timestamp: str, target: Path, observed: int,
                    status_cell_before: str, row_line: str,
                    fingerprint: str,
                    evidence_refs: Tuple[EvidenceRef, ...]) -> Dict[str, Any]:
    """The --anchor receipt face (the commit helper fills the commit facts)."""
    return {
        "record_kind": RECEIPT_RECORD_KIND,
        "schema_version": schema_version,
        "writer": WRITER_ID,
        "operation_id": operation_id,
        "task_id": task_id,
        "action": ANCHOR_ACTION,
        "declared_from": ANCHOR_DECLARED_FROM,
        "basis": basis,
        "from_state": current or "unknown",
        "to_state": effective,
        "reason": basis,
        "timestamp": timestamp,
        "target_file": str(target.resolve()),
        "revision_before": observed,
        "status_cell_before": status_cell_before,
        "row_before_sha256": row_sha256(row_line),
        "input_fingerprint": fingerprint,
        "evidence_refs": [
            {"kind": ref.kind, "value": ref.value,
             "validation": ref.validation}
            for ref in evidence_refs
        ],
        "writer_result": {
            "code": RESULT_OK,
            "observed_revision": None,
            "execution": "succeeded",
        },
        "enforcement": "WARN",
    }


def execute_anchor(
    *,
    target: Path,
    task_id: str,
    basis: str,
    state: Optional[str] = None,
    evidence_refs: Tuple[EvidenceRef, ...] = (),
    operation_id: Optional[str] = None,
    expected_revision: Optional[int] = None,
    schema_version: int = DEFAULT_SCHEMA_VERSION,
    ledger: Optional[Path] = None,
    project_root: Optional[Path] = None,
    now_fn=None,
    anchor_for: Optional[str] = None,
) -> WriterResult:
    """Back-anchor a handwritten cell or repair a witnessed same-state splice."""
    return _anchor_operation(
        target=target, task_id=task_id, basis=basis, state=state, anchor_for=anchor_for,
        evidence_refs=evidence_refs, operation_id=operation_id, expected_revision=expected_revision,
        schema_version=schema_version, ledger=ledger, project_root=project_root, now_fn=now_fn)


def _anchor_operation(*, target, task_id, basis, state, anchor_for, evidence_refs,
                      operation_id, expected_revision, schema_version, ledger,
                      project_root, now_fn=None, dry_run=False):
    """Validate a single anchor request; only a real execution takes write locks."""
    if now_fn is None:
        def now_fn():
            return datetime.now(timezone.utc)

    ledger_path = ledger if ledger is not None else _ledger_path_for(target)
    if operation_id is not None:
        try:
            require_operation_id("operation_id", operation_id)
        except ValueError as exc:
            return WriterResult(
                operation_id=new_operation_id(),
                code="schema_violation",
                detail="malformed operation id refused (pass --operation-id "
                       "as 'op-' + 32 hex, or omit it to mint one): {0}"
                       .format(exc))
    if failure := _validate_receipt_text("--basis", basis, evidence_refs, operation_id):
        return failure
    task_id = task_id.strip()
    if not task_id:
        return _validation_result(
            operation_id, "schema_violation", "task_id must be non-empty")
    basis = (basis or "").strip()
    if not basis:
        return _validation_result(
            operation_id, "schema_violation",
            "basis must be non-empty — the receipt records the declaration "
            "basis (--basis)")
    if state is not None and state not in TASK_STATES:
        return _validation_result(
            operation_id, "schema_violation",
            "state {0!r} not in TASK_STATES {1}".format(state, TASK_STATES))
    if not SCHEMA_VERSION_WINDOW.supports(schema_version):
        return _validation_result(
            operation_id, "schema_version_unsupported",
            "schema version {0} outside supported window {1}-{2}".format(
                schema_version, SCHEMA_VERSION_WINDOW.minimum,
                SCHEMA_VERSION_WINDOW.current))
    if operation_id is None:
        operation_id = new_operation_id()
    fingerprint = canonical_input_fingerprint(
        operation_id=operation_id,
        task_id=task_id,
        from_state=ANCHOR_DECLARED_FROM,
        to_state=state or "committed",
        reason=basis,
        evidence_refs=evidence_refs,
        schema_version=schema_version,
        action=ANCHOR_ACTION, anchor_for=anchor_for,
    )

    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        return _validation_result(
            operation_id, "cross_record_violation",
            "target file not found: {0}".format(target))
    except (OSError, UnicodeDecodeError) as exc:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail="target unreadable ({0}): {1}".format(
                type(exc).__name__, exc))

    with contextlib.ExitStack() as locks:
        try:
            project = _project_owner(target, project_root)
            # DR23-R1-08: the runtime lock is taken only for declarations of
            # completed/committed (state=None means the (b) class, whose
            # effective state is committed) — the SAME condition as
            # _require_row_exit; lock order is runtime then target.
            if not dry_run and project is not None and state in (None, "completed", "committed"):
                _runtime_lock(project, locks)
        except LockContention as exc:
            return WriterResult(
                operation_id=operation_id, code="lock_contention",
                detail=str(exc))
        except (OSError, ValueError) as exc:
            return _validation_result(
                operation_id, "cross_record_violation", str(exc))
        if dry_run:
            try:
                _validate_ledger_role(_canonical_receipt_ledger(target, ledger_path))
            except (OSError, RuntimeError, ValueError) as exc:
                return _validation_result(operation_id, "cross_record_violation", str(exc))
            failure = _check_pending_row(target, ledger_path, text, operation_id, fingerprint, write=False)
            if failure is None:
                text, observed, failure = _check_replay_and_revision(
                    text, ledger_path, operation_id, fingerprint, expected_revision, target=target)
        else:
            text, observed, failure, ledger_path = _locked_replay(
                target=target, ledger_path=ledger_path,
                operation_id=operation_id, fingerprint=fingerprint,
                expected_revision=expected_revision, locks=locks)
        if failure is not None:
            return failure

        try:
            row_index, row_line, row_column = _locate_row_with_column(
                text, task_id)
        except ValueError as exc:
            return _validation_result(
                operation_id, "cross_record_violation", str(exc))
        parts = _raw_cells(row_line)
        cells = parts[1]
        cell_index = _status_cell_index(cells, row_column)
        if cell_index is None:  # pragma: no cover - locate found a cell
            return _validation_result(
                operation_id, "schema_violation",
                "anchored row's status cell vanished (schema_violation)")
        lead, core, trail = _cell_parts(cells[cell_index])
        from task_priority import read_task_state
        current = read_task_state(core)
        try:
            effective, body, failed = _classify_anchor_cell(
                core, current, state, anchor_for, row_line, row_column, operation_id)
        except ValueError as exc:
            return _validation_result(
                operation_id, "schema_violation", str(exc))
        # Real terminal declarations check the facts inside the runtime write lock.
        try:
            _require_anchor_machine_facts(
                target=target, task_id=task_id, state=effective,
                project_root=project_root, independent_archive=bool(failed))
        except (OSError, ValueError) as exc:
            return _validation_result(
                operation_id, "cross_record_violation", str(exc))

        body = STATUS_CELL_OP_SUFFIX_PATTERN.sub("", body).rstrip()
        candidate_cells = list(cells)
        candidate_cells[cell_index] = (
            lead + body + " 〔" + operation_id + "〕" + trail)
        candidate_row = _join_row(parts, candidate_cells)
        reread = detect_row_state(candidate_row, status_column=row_column)
        if reread != effective:
            return _validation_result(
                operation_id, "schema_violation",
                "anchor post-check read {0!r}, expected {1!r} — refusing to "
                "write a row the next reader cannot parse "
                "(schema_violation)".format(reread, effective))

        if dry_run:
            preview = {"row_index_0based": row_index, "row_before": row_line,
                       "row_after": candidate_row, "status_cell_before": core,
                       "effective_state": effective}
            if failed:
                preview["failed_splices"] = failed
            if anchor_for is not None:
                preview["anchor_for"] = anchor_for
            return {"would_execute": True, "observed_revision": observed, "preview": preview,
                    "preview_result": {"operation_id": operation_id, "code": RESULT_OK,
                                       "dry_run": True}}

        timestamp = now_fn().isoformat()
        receipt = _anchor_receipt(
            schema_version=schema_version, operation_id=operation_id,
            task_id=task_id, basis=basis, current=current,
            effective=effective, timestamp=timestamp, target=target,
            observed=observed, status_cell_before=core,
            row_line=row_line, fingerprint=fingerprint,
            evidence_refs=evidence_refs)
        if anchor_for is not None:
            receipt["anchor_for"] = anchor_for
        failure, new_revision = _commit_row_and_receipt(
            target=target, text=text, row_index=row_index,
            row_line=row_line, candidate_row=candidate_row,
            receipt=receipt, ledger_path=ledger_path,
            operation_id=operation_id, task_id=task_id,
            expected_state=effective)
        if failure is not None:
            return failure

        return WriterResult(
            operation_id=operation_id, code=RESULT_OK,
            new_revision=new_revision, execution="succeeded",
            detail="row {0}: anchored a handwritten status cell as {1} "
                   "(declared_from handwritten; receipt {2})".format(
                       task_id, effective, operation_id))


def refresh_candidate_row(line: str, *, operation_id: str,
                          status_column: Optional[int] = None,
                          task_id: Optional[str] = None) -> str:
    """FIX-394 alignment COMPUTE step: refresh one committed terminal row.

    The one-shot alignment surface for rows that are ALREADY at the writer
    terminal state — ``committed`` has an empty legal-transition tuple, so
    no flip can ever re-run on them; their stale mid-flight wording can
    only be fixed in place.  The refresh is surgical and self-verifying:

      1. the row must DETECT as ``committed`` (chain-first, the same
         detection chain the flip path uses) — any other state is refused:
         non-terminal rows change state through the governed flip path;
      2. the status cell must carry EXACTLY ONE ops receipt anchor — an
         unanchored 「committed …」 display prefix was never written by the
         governed writer (the B-1 hand-edit class) and is never re-anchored;
      3. stale progress phrases are cleared from the paren-free span
         before the anchor (:func:`_refresh_progress_prefix`); the
         committed token, the date/narrative parentheses, the anchor's
         position and any brackets after it all survive;
      3b. FIX-422: a bare ``committed`` token (no ✅ completion marker —
         the pre-FIX-422 writer rendering) is re-rendered to the
         canonical ``✅ committed`` family form
         (:func:`_restore_committed_completion_marker`, same
         anchor-prefix scope as the stale refresh);
      4. the anchor is re-stamped to THIS operation's id (the row always
         names its most recent writer operation — same discipline as a
         flip); the post-refresh row must STILL detect as ``committed``.

    Every other cell, the cell padding and the line ending are preserved
    byte-for-byte by construction (the same splice discipline as
    :func:`build_candidate_row`).
    """
    current = detect_row_state(line, status_column=status_column)
    if current is None:
        raise ValueError(
            "refresh_candidate_row: status cell of the anchored row does "
            "not match any known state marker (schema_violation: "
            "record-family v1 vocabulary)")
    if current != "committed":
        raise ValueError(
            "refresh_candidate_row: row is {0!r}, not the terminal state "
            "'committed' — non-terminal rows change state through the "
            "governed flip path, never through the alignment surface "
            "(schema_violation)".format(current))
    parts = _raw_cells(line)
    cells = parts[1]
    cell_index = _status_cell_index(cells, status_column)
    if cell_index is None:  # pragma: no cover - detect_row_state found a cell
        raise ValueError("refresh_candidate_row: status cell vanished")
    _lead, core, _trail = _cell_parts(cells[cell_index])
    anchors = list(_OP_ANCHOR_RE.finditer(core))
    if not anchors:
        raise ValueError(
            "refresh_candidate_row: the committed row carries no ops "
            "receipt anchor 〔op-<32hex>〕 — a cell the governed writer "
            "never wrote is never re-anchored (B-1 hand-edit class; "
            "schema_violation: reconcile by hand)"
            + (_ANCHOR_REMEDY.format(task_id) if task_id else ""))
    if len(anchors) > 1:
        raise ValueError(
            "refresh_candidate_row: ambiguous — {0} ops anchors on one "
            "status cell; refusing to guess which operation owns the row "
            "(schema_violation: reconcile by hand)".format(len(anchors)))
    refreshed_core, _removed = _refresh_progress_prefix(core, "committed")
    refreshed_core, _marker_restored = (
        _restore_committed_completion_marker(refreshed_core))
    anchor_at = _OP_ANCHOR_RE.search(refreshed_core)
    if anchor_at is None:  # pragma: no cover - the anchor span is preserved
        raise ValueError(
            "refresh_candidate_row: ops anchor lost during refresh "
            "(schema_violation)")
    refreshed_core = (
        refreshed_core[:anchor_at.start()] + "〔" + operation_id + "〕"
        + refreshed_core[anchor_at.end():])
    candidate_cells = list(cells)
    lead, _core, trail = _cell_parts(cells[cell_index])
    candidate_cells[cell_index] = lead + refreshed_core + trail
    candidate = _join_row(parts, candidate_cells)
    # FIX-393 collaboration guard: the refreshed row must STILL satisfy
    # the writer-terminal criterion the three parsers key on.
    reread = detect_row_state(candidate, status_column=status_column)
    if reread != "committed":
        raise ValueError(
            "refresh_candidate_row: post-refresh re-check read {0!r}, "
            "expected 'committed' — refusing to write a row the parsers "
            "would no longer recognise as terminal (schema_violation)"
            .format(reread))
    return candidate


def execute_refresh(
    *,
    target: Path,
    task_id: str,
    reason: str,
    evidence_refs: Tuple[EvidenceRef, ...] = (),
    operation_id: Optional[str] = None,
    expected_revision: Optional[int] = None,
    schema_version: int = DEFAULT_SCHEMA_VERSION,
    ledger: Optional[Path] = None,
    now_fn=None,
) -> WriterResult:
    """One governed suffix-alignment write (FIX-394), five-step flow.

    The alignment twin of :func:`execute_update`: same lock/CAS/replay/
    atomic-replace/receipt discipline, but the target row is already at the
    terminal state, so there is no transition to validate — the pre-flight
    instead proves the row IS terminal (chain-first ``committed`` + exactly
    one ops anchor) and carries at least one misalignment: a stale
    progress phrase (FIX-394) and/or a bare ``committed`` token missing
    its ✅ completion marker (FIX-422 — the pre-fix canonical rendering).
    A row with neither resolves to ``ok`` with nothing written and no
    receipt (an honest no-effect operation records no effect); a retried
    operation id replays the original result exactly like a flip.

    The receipt carries ``action=REFRESH_ACTION``, the removed phrase
    list and the FIX-422 ``completion_marker_restored`` flag, so the ops
    ledger can audit exactly what wording the alignment cleared and
    whether the terminal token was re-rendered to the completion-marker
    family form.
    """
    if now_fn is None:
        def now_fn():
            return datetime.now(timezone.utc)

    ledger_path = ledger if ledger is not None else _ledger_path_for(target)

    if operation_id is not None:
        try:
            require_operation_id("operation_id", operation_id)
        except ValueError as exc:
            return WriterResult(
                operation_id=new_operation_id(),
                code="schema_violation",
                detail="malformed operation id refused (pass --operation-id "
                       "as 'op-' + 32 hex, or omit it to mint one): {0}"
                       .format(exc))
    if failure := _validate_receipt_text("--reason", reason, evidence_refs, operation_id):
        return failure
    task_id = task_id.strip()
    if not task_id:
        return _validation_result(
            operation_id, "schema_violation", "task_id must be non-empty")
    if not SCHEMA_VERSION_WINDOW.supports(schema_version):
        return _validation_result(
            operation_id, "schema_version_unsupported",
            "schema version {0} outside supported window {1}-{2} "
            "(record family: markdown task-row table v1)".format(
                schema_version,
                SCHEMA_VERSION_WINDOW.minimum,
                SCHEMA_VERSION_WINDOW.current))
    if operation_id is None:
        operation_id = new_operation_id()
    fingerprint = canonical_input_fingerprint(
        operation_id=operation_id,
        task_id=task_id,
        from_state="committed",
        to_state="committed",
        reason=reason,
        evidence_refs=evidence_refs,
        schema_version=schema_version,
        action=REFRESH_ACTION,
    )
    try:
        request = WriterRequest(
            task_id=task_id,
            expected_revision=expected_revision if expected_revision is not None else 1,
            target_state="committed",
            operation_id=operation_id,
            input_fingerprint=fingerprint,
            evidence_refs=evidence_refs,
        )
    except ValueError as exc:
        return _validation_result(operation_id, "schema_violation", str(exc))

    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        return _validation_result(
            operation_id, "cross_record_violation",
            "target file not found: {0}".format(target))
    except (OSError, UnicodeDecodeError) as exc:
        return WriterResult(
            operation_id=operation_id, code="manual_intervention",
            detail="target unreadable ({0}): {1}".format(
                type(exc).__name__, exc))

    with contextlib.ExitStack() as locks:
        text, observed, failure, ledger_path = _locked_replay(
            target=target, ledger_path=ledger_path,
            operation_id=operation_id, fingerprint=fingerprint,
            expected_revision=expected_revision, locks=locks)
        if failure is not None:
            return failure

        try:
            row_index, row_line, row_column = _locate_row_with_column(
                text, task_id)
        except ValueError as exc:
            return _validation_result(
                operation_id, "cross_record_violation", str(exc))
        current = detect_row_state(row_line, status_column=row_column)
        if current is None:
            return _validation_result(
                operation_id, "schema_violation",
                "anchored row's status cell matches no known state marker "
                "(record-family v1; legacy rows need manual triage)")
        if current != "committed":
            return _validation_result(
                operation_id, "schema_violation",
                "row is {0!r}, not the terminal state 'committed' — the "
                "alignment surface only refreshes terminal rows; "
                "non-terminal rows change state through the governed flip "
                "path".format(current))
        try:
            cells = _raw_cells(row_line)[1]
            cell_index = _status_cell_index(cells, row_column)
            cell_core = _cell_parts(cells[cell_index])[1]
        except (IndexError, TypeError):  # pragma: no cover - detected above
            return _validation_result(
                operation_id, "schema_violation",
                "anchored row's status cell vanished (schema_violation)")
        # F-1 (review-FIX-394-CODE-R0): the anchor-count gate precedes the
        # stale detection — an ambiguous multi-anchor cell is refused even
        # when it carries no stale wording, in the SAME classification the
        # dry-run face reports (check order aligned with _dry_run_refresh);
        # the no-op short-circuit below must never launder a cell this
        # surface cannot unambiguously re-anchor.
        anchor_count = len(_OP_ANCHOR_RE.findall(cell_core))
        if anchor_count == 0:
            return _validation_result(
                operation_id, "schema_violation",
                "the committed row carries no ops receipt anchor "
                "〔op-<32hex>〕 — a cell the governed writer never wrote "
                "is never re-anchored (B-1 hand-edit class; "
                "schema_violation)" + _ANCHOR_REMEDY.format(task_id))
        if anchor_count > 1:
            return _validation_result(
                operation_id, "schema_violation",
                "ambiguous — {0} ops anchors on one status cell; refusing "
                "to guess which operation owns the row "
                "(schema_violation: reconcile by hand)".format(anchor_count))
        stale = find_stale_progress_phrases(
            cell_core, target_state="committed")
        marker_missing = committed_completion_marker_missing(cell_core)
        if not stale and not marker_missing:
            return WriterResult(
                operation_id=operation_id, code=RESULT_OK,
                new_revision=observed, observed_revision=observed,
                execution="succeeded",
                detail="suffix refresh: row {0} is already aligned (no "
                       "stale progress wording before the ops anchor and "
                       "the committed token carries its ✅ completion "
                       "marker) — nothing written, no receipt".format(
                           task_id),
            )
        try:
            candidate_row = refresh_candidate_row(
                row_line, operation_id=operation_id,
                status_column=row_column, task_id=task_id)
        except ValueError as exc:
            return _validation_result(operation_id, "schema_violation",
                                      str(exc))

        def _refresh_extra_check(reread_row, reread_column):
            """FIX-394/FIX-422 invariants the refreshed row must still meet."""
            try:
                reread_cells = _raw_cells(reread_row)[1]
                reread_core = _cell_parts(
                    reread_cells[_status_cell_index(
                        reread_cells, reread_column)])[1]
                reread_stale = find_stale_progress_phrases(
                    reread_core, target_state="committed")
                reread_marker_missing = committed_completion_marker_missing(
                    reread_core)
                reread_anchor_count = len(
                    _OP_ANCHOR_RE.findall(reread_core))
            except (IndexError, TypeError):
                return "refreshed row's status cell vanished"
            if (reread_stale or reread_marker_missing
                    or reread_anchor_count != 1):
                return ("refreshed row invariants violated (stale {0}, "
                        "marker missing {1}, anchors {2}) — adjudicate"
                        .format(reread_stale, reread_marker_missing,
                                reread_anchor_count))
            return None

        timestamp = now_fn().isoformat()
        receipt = {
            "record_kind": RECEIPT_RECORD_KIND,
            "action": REFRESH_ACTION,
            "schema_version": schema_version,
            "writer": WRITER_ID,
            "operation_id": operation_id,
            "task_id": task_id,
            "from_state": "committed",
            "to_state": "committed",
            "reason": reason,
            "stale_phrases_removed": list(stale),
            "completion_marker_restored": marker_missing,
            "timestamp": timestamp,
            "target_file": str(target.resolve()),
            "revision_before": observed,
            "status_cell_before": cell_core,
            "row_before_sha256": row_sha256(row_line),
            "input_fingerprint": fingerprint,
            "evidence_refs": [
                {"kind": ref.kind, "value": ref.value,
                 "validation": ref.validation}
                for ref in request.evidence_refs
            ],
            "writer_result": {
                "code": RESULT_OK,
                "observed_revision": None,
                "execution": "succeeded",
            },
            "enforcement": "WARN",
        }
        failure, new_revision = _commit_row_and_receipt(
            target=target, text=text, row_index=row_index,
            row_line=row_line, candidate_row=candidate_row,
            receipt=receipt, ledger_path=ledger_path,
            operation_id=operation_id, task_id=task_id,
            expected_state="committed",
            extra_check=_refresh_extra_check)
        if failure is not None:
            return failure

        return WriterResult(
            operation_id=operation_id, code=RESULT_OK,
            new_revision=new_revision, execution="succeeded",
            detail="suffix refresh: row {0} aligned ({1} removed; receipt "
                   "{2})".format(task_id, "、".join(stale), operation_id),
        )


def row_line_ending(line_with_ending: str) -> str:
    """Extract the original line ending of a splitlines(keepends=True) row."""
    for ending in ("\r\n", "\n", "\r"):
        if line_with_ending.endswith(ending):
            return ending
    return ""  # last line without a trailing newline stays that way


def _validate_receipt_text(where, reason, refs, operation_id):
    from ledger_identifiers import control_character_refusal

    values = [ref.value for ref in refs if isinstance(ref, EvidenceRef)]
    refusal = control_character_refusal((where, reason), ("--refs", values))
    if refusal:
        # WriterResult uses the narrower L0 code table. The CLI separately
        # presents the full control_character envelope on its validation exit.
        return _validation_result(operation_id, "schema_violation", refusal.message)
    return None


def _validation_result(
    operation_id: Optional[str], code: str, detail: str,
) -> WriterResult:
    """A pre-execution rejection: nothing ran, nothing was locked."""
    return WriterResult(
        operation_id=operation_id or new_operation_id(),
        code=code, detail=detail,
    )


# ── Observation surface (the CAS expectation source) ────────────────────────


#: S1a A.2: the one remedy for every inspect failure (read-only, re-runnable).
_INSPECT_REMEDY = ("按 `cause` 修正目标文件或任务编号后重试；"
                   "`inspect` 只读，可原样重跑")


def inspect_target(
    *,
    target: Path,
    task_id: str,
    ledger: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only observation: anchor, detected state, aggregate revision.

    This is where a caller obtains ``expected_revision`` for the content
    CAS.  Reads nothing but the target and (for context) the receipt count;
    writes nothing, locks nothing.
    """
    # Function-local import: the cold-start import budget is at its cap.
    from cli_diagnostics import refused
    ledger_path = ledger if ledger is not None else _ledger_path_for(target)
    report: Dict[str, Any] = {
        "mode": "inspect",
        "target_file": str(target),
        "task_id": task_id,
        "found": False,
        "observed_revision": None,
    }
    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        report.update(refused(
            "target file not found: {0}".format(target),
            code="schema_violation", cause_key="target_not_found",
            remedy=_INSPECT_REMEDY))
        return report
    except (OSError, UnicodeDecodeError) as exc:
        report.update(refused(
            "target unreadable ({0}): {1}".format(type(exc).__name__, exc),
            code="schema_violation", cause_key="target_unreadable",
            remedy=_INSPECT_REMEDY))
        return report
    report["observed_revision"] = revision_of(text)
    try:
        _, row_line, row_column = _locate_row_with_column(text, task_id)
    except ValueError as exc:
        report.update(refused(str(exc), code="cross_record_violation",
                              remedy=_INSPECT_REMEDY))
        return report
    report["found"] = True
    report["state"] = detect_row_state(row_line, status_column=row_column)
    report["row_sha256"] = row_sha256(row_line)
    report["receipts_on_record"] = sum(
        1 for r in _read_receipts(ledger_path)
        if r.get("task_id") == task_id)
    return report


# ── CLI (the composition-root assembly point) ───────────────────────────────


class ExitCode:
    """Structured exit codes (DoD 5: the four dispositions stay distinct)."""

    OK = 0
    USAGE = 2
    VALIDATION = 3
    CONFLICT = 4
    RETRYABLE = 5
    MANUAL = 6
    # A replay is a success (the original result was returned unchanged) —
    # declared here so the whole structured-code table lives in one place.
    REPLAY = 0


TASK_ROW_UPDATE_RESULT_CODES = {
    RESULT_OK: ExitCode.OK,
    "schema_violation": ExitCode.VALIDATION,
    "cross_record_violation": ExitCode.VALIDATION,
    "illegal_transition": ExitCode.VALIDATION,
    "schema_version_unsupported": ExitCode.VALIDATION,
    "revision_conflict": ExitCode.CONFLICT,
    "operation_id_conflict": ExitCode.CONFLICT,
    "lock_contention": ExitCode.RETRYABLE,
    "manual_intervention": ExitCode.MANUAL,
}
"""Result code → process exit code.  Every entry is the closed contract
enum mapped to its disposition class, so callers can branch on
校验失败/冲突/可重试/需介入 without parsing prose.  (``replay`` is not a
table row: a replayed operation IS code ``'ok'`` — its original result is
returned verbatim and ``main`` merely reads the provenance note from the
detail; there is no separate replay exit code to map.)"""


def _disposition_exit_code(code: str) -> int:
    if code == RESULT_OK:
        return ExitCode.OK
    return TASK_ROW_UPDATE_RESULT_CODES.get(code, ExitCode.MANUAL)


def _parse_refs(pairs: Optional[List[str]]) -> Tuple[EvidenceRef, ...]:
    """Rehydrate the CLI's typed evidence references without guessing kinds."""
    from cli_diagnostics import split_ref_argument

    if not pairs:
        return ()
    refs: List[EvidenceRef] = []
    for pair in pairs:
        kind, value = split_ref_argument(pair)
        if not value:
            raise ValueError(
                "--refs entry {0!r}: expected 'kind=value' or 'kind:value' with kind one of "
                "the contract's evidence reference kinds".format(pair))
        try:
            refs.append(EvidenceRef(kind=kind, value=value))
        except ValueError as exc:
            raise ValueError("--refs entry {0!r}: {1}".format(pair, exc))
    return tuple(refs)


def _emit(payload: Dict[str, Any], as_json: bool) -> None:
    # Output-side UTF-8 discipline (FIX-278's write-side sibling): a Windows
    # console defaults to a legacy codepage (GBK), which cannot encode the
    # state markers this writer prints (✅/🔄/⛔).  Reconfigure stdout to
    # UTF-8 before printing; a stream without reconfigure keeps its behavior
    # (in-memory capture in tests already accepts any unicode).
    for stream in (sys.stdout,):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (OSError, ValueError):  # pragma: no cover - exotic streams
                pass
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    mode = payload.get("mode", "")
    if mode == "dry-run":
        preview = payload.get("preview") or {}
        print("dry-run: would_execute={0} writes_performed={1}".format(
            payload.get("would_execute"), payload.get("writes_performed")))
        if preview.get("row_after") is not None:
            print("  row_before: {0}".format(preview.get("row_before")))
            print("  row_after:  {0}".format(preview.get("row_after")))
        if "status_cell_before" in preview:
            print("  status_cell_before: {0}".format(preview["status_cell_before"]))
            print("  effective_state: {0}".format(preview["effective_state"]))
            print("  operation_id: {0}".format(payload["preview_result"]["operation_id"]))
            print("  observed_revision: {0}".format(payload["observed_revision"]))
            if preview.get("failed_splices"):
                print("  failed_splices: {0}".format(preview["failed_splices"]))
        elif (payload.get("preview_result") or {}).get("replayed"):
            print("  replay: {0}".format(payload["preview_result"]["detail"]))
        if payload.get("refusal"):
            print("  refusal: {0}".format(payload["refusal"]))
        return
    if mode == "inspect":
        for key in ("task_id", "found", "state", "observed_revision",
                    "receipts_on_record"):
            if key in payload:
                print("{0}: {1}".format(key, payload[key]))
        if payload.get("error"):
            print("error: {0}".format(payload["error"]))
        return
    result = payload.get("result", {})
    print("operation: {0}".format(result.get("operation_id")))
    print("code: {0}".format(result.get("code")))
    if result.get("new_revision") is not None:
        print("new_revision: {0}".format(result.get("new_revision")))
    if result.get("observed_revision") is not None:
        print("observed_revision: {0}".format(result.get("observed_revision")))
    if result.get("detail"):
        print("detail: {0}".format(result.get("detail")))


def _dry_run(
    *,
    target: Path,
    task_id: str,
    from_state: Optional[str],
    to_state: str,
    reason: str,
    refs: Tuple[EvidenceRef, ...],
    operation_id: str,
    schema_version: int,
    project_root: Optional[Path] = None,
    ledger: Optional[Path] = None,
    expected_revision: Optional[int] = None,
) -> Dict[str, Any]:
    """Full pre-flight with ZERO writes and ZERO locks (validation-only).

    The preview mirrors the execute path's checks in order and reports the
    candidate row; its ``preview_result.code`` is a *preview* verdict, not a
    WriterResult — a dry run executed nothing, so the contract's
    ``ok ⇒ execution`` invariant must not be laundered into a fake success.
    """
    payload: Dict[str, Any] = {
        "mode": "dry-run",
        "writes_performed": 0,
        "lock_acquired": False,
    }
    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        payload["would_execute"] = False
        payload["refusal"] = {
            "code": "cross_record_violation",
            "detail": "target file not found: {0}".format(target)}
        return payload
    except (OSError, UnicodeDecodeError) as exc:
        payload["would_execute"] = False
        payload["refusal"] = {
            "code": "manual_intervention",
            "detail": "target unreadable ({0}): {1}".format(
                type(exc).__name__, exc)}
        return payload
    payload["observed_revision"] = revision_of(text)

    one_step = from_state is None and to_state == "completed"
    refusal: Optional[Dict[str, str]] = None
    if (not one_step and from_state not in TASK_STATES) or to_state not in TASK_STATES:
        refusal = {"code": "schema_violation",
                   "detail": "from/to must both be members of TASK_STATES"}
    elif SCHEMA_VERSION_WINDOW.supports(schema_version) is False:
        refusal = {"code": "schema_version_unsupported",
                   "detail": "schema version {0} outside window {1}-{2}"
                             .format(schema_version,
                                     SCHEMA_VERSION_WINDOW.minimum,
                                     SCHEMA_VERSION_WINDOW.current)}
    elif not one_step:
        try:
            require_task_transition(from_state, to_state)
        except ValueError as exc:
            refusal = {"code": "illegal_transition", "detail": str(exc)}
    if refusal is None and one_step:
        ledger_path = ledger if ledger is not None else _ledger_path_for(target)
        fingerprint = canonical_input_fingerprint(
            operation_id=operation_id, task_id=task_id.strip(), from_state="", to_state=to_state,
            reason=reason, evidence_refs=refs, schema_version=schema_version, action="complete_chain")
        result = _check_pending_row(target, ledger_path, text, operation_id, fingerprint, write=False)
        if result is None:
            _, _, result = _check_replay_and_revision(
                text, ledger_path, operation_id, fingerprint, expected_revision, target=target)
        if result is not None:
            face = {"operation_id": operation_id, "code": result.code, "detail": result.detail}
            if result.code == RESULT_OK:
                return {**payload, "would_execute": False, "preview_result": {**face, "replayed": True}}
            return {**payload, "would_execute": False, "refusal": face}
    if refusal is None:
        # The machine-facts gate runs BEFORE the row read (DR23-R1-04's 丙
        # expectation): a row without units/archive proof is refused
        # cross_record_violation even when its status cell is fine.
        try:
            if one_step:
                _require_all_row_units(target, task_id, project_root)
            else:
                _require_row_exit(target, task_id, to_state, project_root)
        except (OSError, ValueError) as exc:
            refusal = {"code": "cross_record_violation", "detail": str(exc)}
    if refusal is None:
        try:
            row_index, row_line, row_column = _locate_row_with_column(
                text, task_id)
        except ValueError as exc:
            refusal = {"code": "cross_record_violation", "detail": str(exc)}
    if refusal is None:
        current = detect_row_state(row_line, status_column=row_column)
        if current is None:
            refusal = {"code": "schema_violation",
                       "detail": "status cell matches no known state "
                                 "marker (record-family v1); "
                                 + _HANDWRITTEN_REMEDY.format(task_id)}
        elif (current == to_state if one_step else current != from_state):
            refusal = {"code": "revision_conflict",
                       "detail": "state-level CAS: row is {0!r}, "
                                 "request expects {1!r}".format(
                                     current, from_state)}
        else:
            try:
                chain = _completion_chain(current) if one_step else (from_state, to_state)
                candidate = _build_row_chain(row_line, chain, operation_id, row_column)
            except ValueError as exc:
                # A splice the reader refuses is a schema violation — NOT a
                # cross-record one (DR23-R1-04: unit-registered + splice
                # failure reads schema_violation).
                refusal = {"code": "schema_violation", "detail": str(exc)}
            else:
                payload["preview"] = {
                    "row_index_0based": row_index,
                    "row_before": row_line,
                    "row_after": candidate,
                }
                if one_step:
                    payload["preview"]["transition_chain"] = list(chain)
    payload["would_execute"] = refusal is None
    if refusal is not None:
        payload["refusal"] = refusal
    else:
        payload["preview_result"] = {
            "operation_id": operation_id,
            "code": RESULT_OK,
            "dry_run": True,
            "detail": "preview only — no lock taken, nothing written; the "
                      "execute path re-validates everything under the lock",
        }
    return payload


def _dry_run_refresh(
    *,
    target: Path,
    task_id: str,
    reason: str,
    operation_id: str,
    schema_version: int,
    expected_revision: Optional[int] = None,
) -> Dict[str, Any]:
    """FIX-394 alignment pre-flight with ZERO writes and ZERO locks.

    Mirrors :func:`execute_refresh`'s checks in order (the same preview
    discipline as the flip path's ``_dry_run``): a preview verdict is NOT a
    WriterResult — the execute path re-validates everything under the lock.
    A row with no stale phrase AND no bare committed token (FIX-422)
    previews ``row_after == row_before`` (the honest zero-change face the
    execute path resolves as a no-op).
    """
    payload: Dict[str, Any] = {
        "mode": "dry-run",
        "writes_performed": 0,
        "lock_acquired": False,
    }
    try:
        text = _read_file_text(target)
    except FileNotFoundError:
        payload["would_execute"] = False
        payload["refusal"] = {
            "code": "cross_record_violation",
            "detail": "target file not found: {0}".format(target)}
        return payload
    except (OSError, UnicodeDecodeError) as exc:
        payload["would_execute"] = False
        payload["refusal"] = {
            "code": "manual_intervention",
            "detail": "target unreadable ({0}): {1}".format(
                type(exc).__name__, exc)}
        return payload
    payload["observed_revision"] = revision_of(text)

    refusal: Optional[Dict[str, str]] = None
    if not SCHEMA_VERSION_WINDOW.supports(schema_version):
        refusal = {"code": "schema_version_unsupported",
                   "detail": "schema version {0} outside window {1}-{2}"
                             .format(schema_version,
                                     SCHEMA_VERSION_WINDOW.minimum,
                                     SCHEMA_VERSION_WINDOW.current)}
    elif (expected_revision is not None
            and payload["observed_revision"] != expected_revision):
        refusal = {"code": "revision_conflict",
                   "detail": "content-level CAS: expected_revision {0} != "
                             "observed {1}".format(
                                 expected_revision,
                                 payload["observed_revision"])}
    if refusal is None:
        try:
            row_index, row_line, row_column = _locate_row_with_column(
                text, task_id)
            current = detect_row_state(row_line, status_column=row_column)
            if current is None:
                refusal = {"code": "schema_violation",
                           "detail": "status cell matches no known state "
                                     "marker (record-family v1)"}
            elif current != "committed":
                refusal = {"code": "schema_violation",
                           "detail": "row is {0!r}, not the terminal "
                                     "state 'committed' — the alignment "
                                     "surface only refreshes terminal "
                                     "rows".format(current)}
            else:
                cells = _raw_cells(row_line)[1]
                cell_core = _cell_parts(
                    cells[_status_cell_index(cells, row_column)])[1]
                anchor_count = len(_OP_ANCHOR_RE.findall(cell_core))
                if anchor_count == 0:
                    refusal = {"code": "schema_violation",
                               "detail": "the committed row carries no "
                                         "ops receipt anchor 〔op-<32hex>〕 "
                                         "(B-1 hand-edit class; never "
                                         "re-anchored)"
                                         + _ANCHOR_REMEDY.format(task_id)}
                elif anchor_count > 1:
                    refusal = {"code": "schema_violation",
                               "detail": "ambiguous — {0} ops anchors on "
                                         "one status cell".format(
                                             anchor_count)}
                else:
                    stale = find_stale_progress_phrases(
                        cell_core, target_state="committed")
                    marker_missing = committed_completion_marker_missing(
                        cell_core)
                    if stale or marker_missing:
                        candidate = refresh_candidate_row(
                            row_line, operation_id=operation_id,
                            status_column=row_column, task_id=task_id)
                    else:
                        # Already aligned: the execute path is an honest
                        # no-op (no re-anchor, no write, no receipt) — the
                        # preview mirrors that exactly instead of showing
                        # an anchor swap that would never happen.
                        candidate = row_line
                    payload["preview"] = {
                        "row_index_0based": row_index,
                        "row_before": row_line,
                        "row_after": candidate,
                        "stale_phrases_found": list(stale),
                        "completion_marker_missing": marker_missing,
                        "already_aligned": not (stale or marker_missing),
                    }
        except ValueError as exc:
            refusal = {"code": "cross_record_violation", "detail": str(exc)}
    payload["would_execute"] = refusal is None
    if refusal is not None:
        payload["refusal"] = refusal
    else:
        payload["preview_result"] = {
            "operation_id": operation_id,
            "code": RESULT_OK,
            "dry_run": True,
            "detail": "preview only — no lock taken, nothing written; the "
                      "execute path re-validates everything under the lock",
        }
    return payload


def add_create_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--task", required=True, help="New task ID")
    parser.add_argument("--title", required=True, help="Task description")
    parser.add_argument("--priority", required=True, help="P0, P1 or P2")
    parser.add_argument("--acceptance", required=True, help="Completion criteria")
    parser.add_argument("--depends-on", action="append", default=[], help="Other task IDs, separated by commas")
    parser.add_argument("--version", help="Target release version (default: 未规划版本)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without locks or writes")
    parser.add_argument("--operation-id", help="Reuse the same op-<32 hex> ID to retry")
    parser.add_argument("--expected-revision", type=int, help="Require the tracker to match this content revision")
    parser.add_argument("--json", action="store_true", default=True, help="Write JSON (default)")
    parser.add_argument("--text", dest="json", action="store_false", help="Write human-readable output")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The module-owned option fact source (single source of truth).

    The engine's ``task-row-update`` subparser calls this same face when it
    wires dispatch (batch-2.0 integration, FEAT-055 — governance_cost
    pattern), so every option is defined exactly once and an engine
    Namespace can flow straight into the executor without an argv
    round-trip (FEAT-047 P2-1 caliber). ``main`` stays self-contained on
    top of it.
    """
    parser.add_argument("--task", required=True,
                        help="Task id to anchor (ID column, exact match; an "
                             "ambiguous anchor is refused, never guessed)")
    parser.add_argument("--from", dest="from_state", default=None,
                        choices=list(TASK_STATES),
                        help="Expected current state (state-level CAS; "
                             "omit with --to completed for one-step closure)")
    parser.add_argument("--to", dest="to_state", default=None,
                        choices=list(TASK_STATES),
                        help="Target state — a legal TASK_TRANSITIONS "
                             "successor; required for --dry-run and execute")
    parser.add_argument("--reason", default=None,
                        help="Human-readable reason recorded on the receipt; "
                             "required for --dry-run and execute")
    from cli_diagnostics import REF_ARGUMENT_METAVAR
    parser.add_argument("--refs", action="append", default=[],
                        metavar=REF_ARGUMENT_METAVAR,
                        help="Typed evidence reference (e.g. repo_file:path/to/file; "
                             "accepts KIND=VALUE too); repeatable")
    parser.add_argument("--operation-id", default=None,
                        help="Operation id for retry/idempotency (op- + 32 "
                             "hex); minted fresh when omitted — pass the "
                             "SAME id to retry an operation, a NEW id for a "
                             "different intent")
    parser.add_argument("--expected-revision", type=int, default=None,
                        help="Content-level CAS expectation (from --inspect "
                             "observed_revision); omitted = rely on the "
                             "short-term lock + state-level CAS")
    parser.add_argument("--schema-version", type=int,
                        default=DEFAULT_SCHEMA_VERSION,
                        help="Record-family schema version (default %(default)s; "
                             "outside the supported window the write is "
                             "refused)")
    parser.add_argument("--file", default=os.path.join(
                            ".governance", "plan-tracker.md"),
                        help="Governed table file (default: "
                             "%(default)s)")
    parser.add_argument("--ledger", default=None,
                        help="Operation-receipt ledger (default: "
                             "<file>.ops.jsonl sidecar)")
    parser.add_argument("--inspect", action="store_true",
                        help="Read-only observation: anchor, state, "
                             "observed_revision (the CAS expectation source)")
    parser.add_argument("--refresh-suffix", action="store_true",
                        help="FIX-394 alignment surface: refresh a "
                             "writer-committed TERMINAL row's status cell "
                             "(clear stale mid-flight progress wording, "
                             "re-anchor to this operation, receipt). "
                             "Refuses non-terminal or unanchored rows; "
                             "--from/--to do not apply (terminal rows "
                             "have no outgoing legal transition)")
    parser.add_argument("--basis", default=None,
                        help="Why the handwritten state is declared (required "
                             "with --anchor; recorded on the receipt)")
    parser.add_argument("--anchor", action="store_true",
                        help="REL-108 S23 back-anchor: declare a handwritten "
                             "status cell that has NO marker (with --state) "
                             "or add the missing ops anchor to a cell that "
                             "reads committed (state omitted or committed). "
                             "Repair a readable cell only for a witnessed failing splice. "
                             "Example: task-row-update --task FIX-123 "
                             "--anchor --state dev --basis '存量手写行补锚'")
    parser.add_argument("--anchor-for", choices=list(TASK_STATES),
                        help="Under --anchor, name a legal successor whose ordinary "
                             "splice fails; the current state is preserved")
    parser.add_argument("--state", dest="anchor_state", default=None,
                        choices=list(TASK_STATES),
                        help="State to declare or preserve in a repaired cell under "
                             "--anchor (bound to contracts.TASK_STATES); "
                             "completed/committed additionally require the "
                             "§K2 rule two machine facts")
    parser.add_argument("--dry-run", action="store_true",
                        help="Full pre-flight, zero writes, zero locks; "
                             "prints the candidate row (progressive rollout: "
                             "pair with --inspect to rehearse a transition "
                             "before executing it)")
    parser.add_argument("--json", action="store_true",
                        help="Machine-readable JSON output (default posture "
                             "of the writer; text rendering is the courtesy "
                             "view)")
    parser.add_argument("--text", dest="json", action="store_false",
                        help="Human-readable rendering instead of JSON")
    parser.set_defaults(json=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task-row-update",
        description=(
            "Governed single write path for plan-tracker task-row state "
            "flips (FEAT-051, contracts m0-r1 consumer). Refuses anything "
            "the frozen transition table, CAS or replay protocol rejects."))
    add_arguments(parser)
    return parser


def _result_refusal(message, *, cause_key, remedy):
    """A hand-built ``mode: result`` refusal with the shared envelope.

    The ``result`` face keeps its exact three keys (``operation_id``,
    ``code``, ``detail``); the envelope members sit at the top level, the
    same layer as ``--inspect``'s failure report (R4 §2.14).  ``refused``
    is imported in-function (the cold-start import budget is at its cap).
    """
    from cli_diagnostics import refused
    payload = {
        "mode": "result",
        "result": {"operation_id": None, "code": "schema_violation",
                   "detail": str(message)},
    }
    payload.update(refused(str(message), code="schema_violation",
                           cause_key=cause_key, remedy=remedy))
    return payload


def _run_anchor_mode(args: argparse.Namespace,
                     parser: argparse.ArgumentParser,
                     target: Path, ledger: Optional[Path],
                     refs: Tuple[EvidenceRef, ...],
                     project: Optional[Path]) -> int:
    """REL-108 S23 ``--anchor`` dispatch (the executor's anchor segment).

    It is not a transition (no --from/--to/--reason); everything else
    (operation id, schema version, CAS, ledger, replay) behaves like the
    flip path. The refusal face stays the writer's own (mode: result).
    """
    if args.inspect or args.refresh_suffix:
        parser.error(
            "--anchor is its own mode: it does not combine with "
            "--inspect/--refresh-suffix")
    if (args.from_state is not None or args.to_state is not None
            or args.reason is not None):
        parser.error(
            "--anchor declares a handwritten status cell: "
            "--from/--to/--reason do not apply; pass --state and "
            "--basis")
    basis = getattr(args, "basis", None)
    if basis is None:
        parser.error(
            "--basis is required for --anchor (the receipt records the "
            "declaration basis)")
    if args.operation_id is not None:
        try:
            require_operation_id("operation_id", args.operation_id)
        except ValueError as exc:
            _emit(_result_refusal(
                "malformed operation id refused (pass --operation-id "
                "as 'op-' + 32 hex, or omit it to mint one): {0}".format(
                    exc),
                cause_key="operation_id_invalid",
                remedy="按 `cause` 修正 `--operation-id` 的写法后重试"),
                args.json)
            return ExitCode.VALIDATION
    anchor_state = getattr(args, "anchor_state", None)
    options = dict(
        target=target, task_id=args.task, basis=basis,
        anchor_for=getattr(args, "anchor_for", None),
        state=anchor_state, evidence_refs=refs,
        operation_id=args.operation_id,
        expected_revision=args.expected_revision,
        schema_version=args.schema_version, ledger=ledger,
        project_root=project)
    if args.dry_run:
        outcome = _anchor_operation(**options, dry_run=True)
        preview = {"mode": "dry-run", "writes_performed": 0, "lock_acquired": False}
        if isinstance(outcome, WriterResult):
            preview["would_execute"] = False
            result_face = {"operation_id": outcome.operation_id, "code": outcome.code,
                           "detail": outcome.detail, "observed_revision": outcome.observed_revision}
            if outcome.code != RESULT_OK:
                preview["refusal"] = result_face
                _emit(preview, args.json)
                return _disposition_exit_code(outcome.code)
            result_face.update(dry_run=True, replayed=True, new_revision=outcome.new_revision,
                               execution=outcome.execution)
            preview["preview_result"] = result_face
        else:
            preview.update(outcome)
        _emit(preview, args.json)
        return ExitCode.OK
    result = execute_anchor(**options)
    replayed = (result.detail or "").startswith("replay of operation")
    result_face = {
        "operation_id": result.operation_id,
        "code": result.code,
        "action": ANCHOR_ACTION,
        "declared_from": ANCHOR_DECLARED_FROM,
        "new_revision": result.new_revision,
        "observed_revision": result.observed_revision,
        "execution": result.execution,
        "detail": result.detail,
    }
    if result.code == RESULT_OK and not replayed:
        result_face["authority_ledger"] = mirror_authority_ledger(
            target, task_id=args.task, action=ANCHOR_ACTION,
            from_state=ANCHOR_DECLARED_FROM,
            to_state=anchor_state or "committed",
            reason=basis, operation_id=result.operation_id)
    _emit({"mode": "result", "result": result_face}, args.json)
    if result.code == RESULT_OK:
        return ExitCode.REPLAY if replayed else ExitCode.OK
    return _disposition_exit_code(result.code)


def _execute(args: argparse.Namespace,
             parser: argparse.ArgumentParser) -> int:
    """Shared executor behind ``main`` and the engine dispatch face.

    ``parser`` is used only for usage-level refusals (``parser.error`` keeps
    the argparse exit-2 + usage-text contract identical on both paths).
    """
    explicit = getattr(args, "project_root", None)
    project = Path(explicit).resolve() if explicit else None
    target = project / args.file if project else Path(args.file)
    if project is None:
        for parent in target.absolute().parents:
            if (parent / ".governance").is_dir():
                project = parent
                break
            if (parent / ".git").exists():
                break
    ledger = Path(args.ledger) if args.ledger else None
    if ledger is not None and explicit:
        ledger = project / ledger

    if not args.inspect:
        from ledger_identifiers import control_character_refusal

        if args.dry_run:
            try:
                candidate_ledger = ledger if ledger is not None else _ledger_path_for(target)
                _validate_ledger_role(_canonical_receipt_ledger(target, candidate_ledger))
            except (OSError, RuntimeError, ValueError) as exc:
                payload = _result_refusal(str(exc), cause_key="receipt_ledger_invalid",
                                          remedy="传入独立于任务表与运行时文件的回执账本。")
                _emit({**payload, "mode": "dry-run", "would_execute": False, "writes_performed": 0,
                       "lock_acquired": False, "refusal": payload["result"]}, args.json)
                return ExitCode.VALIDATION
        reason = (("--basis", args.basis) if getattr(args, "anchor", False)
                  else ("--reason", args.reason))
        refusal = control_character_refusal(reason, ("--refs", args.refs))
        if refusal:
            result = {"operation_id": None, "code": refusal.code, "detail": refusal.message}
            if args.dry_run:
                face = {"mode": "dry-run", "would_execute": False, "writes_performed": 0,
                        "lock_acquired": False, "refusal": result}
            else:
                face = {"mode": "result", "result": result}
            _emit({**face, **refusal.envelope()}, args.json)
            return ExitCode.VALIDATION

    try:
        refs = _parse_refs(args.refs)
    except ValueError as exc:
        payload = _result_refusal(
            str(exc), cause_key="refs_invalid",
            remedy="按 `cause` 修正 `--refs` 的写法后重试")
        _emit(payload, args.json)
        return ExitCode.VALIDATION

    if getattr(args, "anchor_for", None) is not None and (
            not getattr(args, "anchor", False) or args.inspect):
        parser.error("--anchor-for requires --anchor and does not apply to --inspect")

    if args.inspect:
        report = inspect_target(target=target, task_id=args.task,
                                ledger=ledger)
        _emit({"mode": "inspect", **report}, args.json)
        return ExitCode.OK if report.get("found") else ExitCode.VALIDATION

    # REL-108 S23 back-anchor surface: declare a hand-written cell (no
    # marker) or add the missing ops anchor to an unanchored committed cell.
    if getattr(args, "anchor", False):
        return _run_anchor_mode(args, parser, target, ledger, refs, project)

    # FIX-394 alignment surface: terminal-row suffix refresh.  --from/--to
    # do not apply (committed has no outgoing legal transition) — a usage-
    # level refusal keeps the flag combinations honest.  Everything else
    # (CAS, operation id, schema version, ledger, dry-run) behaves exactly
    # like the flip path.
    if args.refresh_suffix:
        if args.from_state is not None or args.to_state is not None:
            parser.error(
                "--refresh-suffix is the terminal-row alignment surface: "
                "--from/--to do not apply (the terminal state has no "
                "outgoing legal transition); pass --task and --reason "
                "only")
        if args.reason is None:
            parser.error("--reason is required for --refresh-suffix")
        if args.operation_id is not None:
            try:
                require_operation_id("operation_id", args.operation_id)
            except ValueError as exc:
                _emit(_result_refusal(
                    "malformed operation id refused (pass --operation-id "
                    "as 'op-' + 32 hex, or omit it to mint one): {0}".format(
                        exc),
                    cause_key="operation_id_invalid",
                    remedy="按 `cause` 修正 `--operation-id` 的写法后重试"),
                    args.json)
                return ExitCode.VALIDATION
        operation_id = args.operation_id or new_operation_id()
        if args.dry_run:
            payload = _dry_run_refresh(
                target=target, task_id=args.task, reason=args.reason,
                operation_id=operation_id,
                schema_version=args.schema_version,
                expected_revision=args.expected_revision)
            _emit({"mode": "dry-run", **payload}, args.json)
            return ExitCode.OK if payload["would_execute"] \
                else _disposition_exit_code(payload["refusal"]["code"])
        result = execute_refresh(
            target=target, task_id=args.task, reason=args.reason,
            evidence_refs=refs, operation_id=args.operation_id,
            expected_revision=args.expected_revision,
            schema_version=args.schema_version, ledger=ledger)
        replayed = (result.detail or "").startswith("replay of operation")
        result_face = {
            "operation_id": result.operation_id,
            "code": result.code,
            "action": REFRESH_ACTION,
            "new_revision": result.new_revision,
            "observed_revision": result.observed_revision,
            "execution": result.execution,
            "detail": result.detail,
        }
        if result.code == RESULT_OK and not replayed \
                and "already aligned" in (result.detail or ""):
            result_face["changed"] = False
        # FEAT-093 dual-write mirror (progressive, OFF by default): mirror
        # the committed effect into the authority ledger when the switch is
        # on; the outcome is disclosed on the payload, never on the frozen
        # WriterResult, and a mirror failure never rolls the row back.
        if result.code == RESULT_OK and not replayed:
            result_face["authority_ledger"] = mirror_authority_ledger(
                target, task_id=args.task, action=REFRESH_ACTION,
                from_state="", to_state="committed",
                reason=args.reason, operation_id=result.operation_id)
        _emit({"mode": "result", "result": result_face}, args.json)
        if result.code == RESULT_OK:
            return ExitCode.REPLAY if replayed else ExitCode.OK
        return _disposition_exit_code(result.code)

    # Preserve the explicit single-hop contract. Only the new implicit
    # completed path supplies a default reason and infers the source.
    one_step = args.from_state is None and args.to_state == "completed"
    reason = (args.reason if args.reason is not None else
              "Reconcile task row with certified work-unit exits" if one_step else None)
    missing = [name for name, value in (
        ("--from", "inferred" if one_step else args.from_state), ("--to", args.to_state),
        ("--reason", reason)) if value is None]
    if missing:
        parser.error(
            "{0} are required for --dry-run/execute (use --inspect for a "
            "read-only observation)".format(", ".join(missing)))

    if args.dry_run:
        # Same operation-id pre-check as the execute path: a preview must
        # never carry a suffix the contract would refuse on execution.
        if args.operation_id is not None:
            try:
                require_operation_id("operation_id", args.operation_id)
            except ValueError as exc:
                _emit(_result_refusal(
                    "malformed operation id refused (pass --operation-id "
                    "as 'op-' + 32 hex, or omit it to mint one): {0}".format(
                        exc),
                    cause_key="operation_id_invalid",
                    remedy="按 `cause` 修正 `--operation-id` 的写法后重试"),
                    args.json)
                return ExitCode.VALIDATION
        operation_id = args.operation_id or new_operation_id()
        payload = _dry_run(
            target=target, task_id=args.task, from_state=args.from_state,
            to_state=args.to_state, reason=reason, refs=refs,
            operation_id=operation_id, schema_version=args.schema_version,
            project_root=project, ledger=ledger, expected_revision=args.expected_revision)
        _emit({"mode": "dry-run", **payload}, args.json)
        return ExitCode.OK if payload["would_execute"] or payload.get("preview_result", {}).get("replayed") \
            else _disposition_exit_code(payload["refusal"]["code"])

    result = execute_update(
        target=target, task_id=args.task, from_state=args.from_state,
        to_state=args.to_state, reason=reason, evidence_refs=refs,
        operation_id=args.operation_id,
        expected_revision=args.expected_revision,
        schema_version=args.schema_version, ledger=ledger, project_root=project)
    replayed = (result.detail or "").startswith("replay of operation")
    result_face = {
        "operation_id": result.operation_id,
        "code": result.code,
        "new_revision": result.new_revision,
        "observed_revision": result.observed_revision,
        "execution": result.execution,
        "detail": result.detail,
    }
    # FEAT-093 dual-write mirror (progressive, OFF by default; see
    # mirror_authority_ledger for the honesty contract).
    if result.code == RESULT_OK and not replayed:
        actual_from = args.from_state
        if one_step:
            receipts = _read_receipts(ledger if ledger is not None else _ledger_path_for(target))
            receipt = next((r for r in receipts if r.get("operation_id") == result.operation_id), {})
            actual_from = receipt.get("from_state")
        result_face["authority_ledger"] = mirror_authority_ledger(
            target, task_id=args.task, action="state_flip",
            from_state=actual_from, to_state=args.to_state,
            reason=reason, operation_id=result.operation_id) if actual_from is not None else {
                "status": "failed", "detail": "completion receipt unavailable for mirroring"}
    _emit({"mode": "result", "result": result_face}, args.json)
    if result.code == RESULT_OK:
        return ExitCode.REPLAY if replayed else ExitCode.OK
    return _disposition_exit_code(result.code)


def main(argv=None) -> int:
    """CLI handler — also the dotted-path assembly point for a composition
    root (``task_row_update.main``).  Self-contained: ``python
    task_row_update.py ...`` runs the same code path."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    return _execute(args, parser)


def cmd_task_row_update(args) -> int:
    """Engine dispatch face (batch-2.0 integration wiring, FEAT-055).

    Consumes the engine's already-parsed Namespace — the same attribute
    surface ``main`` produces after ``parse_args`` — and runs the identical
    executor; there is no Namespace→argv→main re-parse (FEAT-047 P2-1
    caliber).
    """
    return _execute(args, _build_parser())


def cmd_task_row_create(args) -> int:
    from task_row_mutations import cmd_task_row_create as run

    return run(args)


# ── FEAT-093 authority-ledger dual-write mirror (progressive, OFF by default)

def mirror_authority_ledger(target: Path, *, task_id: str, action: str,
                            from_state: str, to_state: str,
                            reason: str = "",
                            operation_id: Optional[str] = None) -> Dict[
                                str, Any]:
    """Mirror one COMMITTED row write into the authority ledger (FEAT-093).

    Progressive adoption (execution-packet assumption_record: 写路径先双写
    后读切换): when the ``GOVERNANCE_AUTHORITY_LEDGER`` switch is OFF — the
    shipped default — this is a no-op returning ``{"status": "off"}`` and
    the legacy path stays byte-identical.  When ON, the state change is
    appended as a ``task_state_changed`` event into the ledger bound to the
    target's governance dir (``<target>.parent``).

    Honesty contract: this is a POST-COMMIT mirror, not a distributed
    transaction.  The row write already happened (its own receipt is on the
    ops sidecar); a mirror failure is DISCLOSED in the returned face and
    reconciled later by ``authority-ledger migrate`` / ``rebuild`` — it
    never silently disappears, and it never rolls the committed row back.
    The mirror outcome rides the CLI payload (``authority_ledger`` key),
    NOT the frozen WriterResult (consumed read-only).
    """
    try:
        import authority_ledger  # noqa: PLC0415 (deliberate: peer leaf,
        # function-local so the cold-load import face of this module stays
        # stdlib + contracts — the same trade bootstrap_aggregate._behavior
        # makes)
    except ImportError as exc:  # pragma: no cover - packaging damage
        return {"status": "unavailable", "detail": str(exc)}
    try:
        plan_path = target.parent / "plan-tracker.md"
        plan_text = plan_path.read_text(encoding="utf-8") \
            if plan_path.is_file() else ""
        if not authority_ledger.switch_enabled(
                plan_text, environ=os.environ):
            return {"status": "off"}
        writer = authority_ledger.LedgerWriter(target.parent)
        if action == REFRESH_ACTION:
            outcome = writer.record_task_state_change(
                task_id, from_state="〔suffix refresh〕",
                to_state="committed",
                reason=reason or "FIX-394 suffix refresh mirror",
                operation_id=operation_id)
        else:
            outcome = writer.record_task_state_change(
                task_id, from_state=from_state, to_state=to_state,
                reason=reason, operation_id=operation_id)
        return outcome
    except Exception as exc:  # noqa: BLE001 - disclosed, never fatal here
        return {"status": "failed", "detail": "{0}: {1}".format(
            type(exc).__name__, exc)}


# ``ExitCode.REPLAY`` is declared with the structured-code table above.


if __name__ == "__main__":  # pragma: no cover - direct invocation seam
    sys.exit(main())
