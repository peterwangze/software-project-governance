"""FIX-690: review-segment fuse — segment counting + per-line path windows.

The FIX-657 escalation / user-acceptance judgment (V3/V3E, the recovery
records, the accepted-degraded chain) is retired by DEC-592 item (1)
「不问了，自动换做法并告诉我」 (see also DEC-638 and DEC-640): a review line
that reaches its rework limit registers a new approach
(``goal-bridge --action path-switch``) and keeps going — it never stops to
ask the user.  What stays in this module:

  * the registry limit ``review_segment_fuse.max_rework_rounds`` (fallback
    3 with a warning, P9); ``loop_fuses`` is never consulted;
  * per-segment NEEDS_CHANGE counting behind Check 30's V6 gate — a segment
    ends at a pass terminal (APPROVED / APPROVED_WITH_NOTES) or at a
    BLOCKED round (the line must switch approach there);
  * the per-line review-path rework window.  It has exactly ONE
    implementation, ``goal_bridge.review_path_window`` (FIX-690 K1; used by
    the registration entry, the reconciler and ``review-record``).  This
    module only delegates to it — it never keeps a second counting rule
    (design §3.7);
  * the historical-path-record cut-off ``PATH_RECORD_EFFECTIVE_DATE`` used
    by Check 30's V7b (design §2.1): a path record before that day is
    disclosed, not judged.

Boundaries (REL-111 design, addendum-1 §11.2): pure computation plus
read-only collection — no writes, no imports of ``review_domain``; roots are
supplied by the caller (``check_review_closure``).  A ledger that cannot be
read is reported as ``no_conclusion`` — never as "no limit round" (N-32).
"""

from datetime import date
from pathlib import Path

__all__ = [
    "FUSE_FALLBACK_LIMIT",
    "PATH_RECORD_EFFECTIVE_DATE",
    "evaluate_fuse",
    "line_path_window",
    "line_review_rounds",
    "load_segment_fuse_limit",
    "segment_rework_state",
]

# FIX-690 §2.1 / design §2.1 (line 64): a path record registered before this
# day is a historical segment — Check 30 V7b discloses its missing fields
# instead of judging it.  The value is this release's (0.103.4) release day
# and MUST EQUAL the actual release day: a path record written by an older
# version on or after the effective date carries no new fields, so a date set
# too early would JUDGE it as a failure instead of disclosing it (the
# consumer only compares dates, never which version wrote a record).  If the
# release day moves, change this constant together with
# ``infra/loop_workflow.py``'s ``ARCHIVE_EVIDENCE_EFFECTIVE_DATE`` to the
# actual release day, and re-take the readings and the review binding on the
# changed tree before the release (the release checklist names this step).
# The current value, date(2026, 12, 28), is release 0.103.4's release day,
# re-pinned at the candidate re-freeze (C4, the night of 2026-12-27) from
# C3's value (date(2026, 12, 27), the earliest possible release day then)
# because C3 was not released.
PATH_RECORD_EFFECTIVE_DATE = date(2026, 12, 28)

FUSE_FALLBACK_LIMIT = 3  # REVIEW_MAX_ROUNDS fallback (registry unreadable)

_PASS_CONCLUSIONS = ("APPROVED", "APPROVED_WITH_NOTES")
_FACT_ONLY_CONCLUSIONS = ("ABORTED", "UNKNOWN")
_CANONICAL_CHAIN = "canonical"


def load_segment_fuse_limit(plugin_home=None):
    """Registry ``review_segment_fuse.max_rework_rounds`` with a safe fallback.

    Returns ``(limit, warnings)``. A missing registry, a missing key or a
    non-integer value falls back to 3 with a warning (P9); ``loop_fuses`` is
    never consulted (it counts unit back-edges, not review rounds).
    """
    try:
        from loop_engine import load_loop_registry
    except ImportError:  # pragma: no cover - direct-script contexts
        return FUSE_FALLBACK_LIMIT, [
            "review_segment_fuse: loop_engine unavailable; fell back to 3"]
    data, issues = load_loop_registry(plugin_home)
    if data is None:
        return FUSE_FALLBACK_LIMIT, [
            "review_segment_fuse: registry unreadable ({}); fell back to 3"
            .format("; ".join(issues) or "no detail")]
    value = data.get("review_segment_fuse")
    limit = value.get("max_rework_rounds") if isinstance(value, dict) else None
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return FUSE_FALLBACK_LIMIT, [
            "review_segment_fuse: max_rework_rounds missing or not a "
            "positive int; fell back to 3"]
    return limit, []


def _decider_is_user(decision):
    """R5 note 3 (FIX-690 K2): a USER decision row starts with 用户.

    The old test was a substring test, so a coordination-persona row —
    「协调者（……用户经对话裁决委托……）」 — counted as a user decision.
    Every ledger spelling of a real user row starts with 用户
    (``用户``, ``用户（Q-xxxx）``, ``用户（日期 对话原话）``); the
    coordinator's own rows start with 协调者.

    N-1: the judgment has exactly one source after the K5 merge —
    ``goal_bridge.decider_is_user`` (the same leading-用户 rule the entry
    uses).  This module keeps the local implementation only as the
    pre-merge fallback for trees where the bridge does not export it yet;
    an import failure falls back, an unexpected error does not.

    K2R2 must fix 1: the shared function takes the DECIDER CELL, not the
    whole decision row — pass ``decision["decider"]`` (or the string the
    caller already supplied), never the dict.  Passing the row would make
    ``str(...)`` start with ``{`` and reject every user decision.
    """
    cell = decision.get("decider") if isinstance(decision, dict) else decision
    try:
        from goal_bridge import decider_is_user as shared
    except ImportError:  # pre-K5 bridge: keep the local rule
        shared = None
    if shared is not None:
        return bool(shared(cell))
    return str(cell or "").strip().startswith("用户")


def _parse_round(entry):
    if entry.get("registered_round") is not None:
        return int(entry["registered_round"])
    rid = str(entry.get("id") or "")
    idx = rid.rfind("-R")
    if idx >= 0 and rid[idx + 2:].isdigit():
        return int(rid[idx + 2:])
    return 0


def _normalize(conclusion):
    text = str(conclusion or "").strip().upper()
    if text == "NEEDS_CHANGES":
        return "NEEDS_CHANGE"
    return text or "UNKNOWN"


def _day(value):
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        from datetime import date
        return date.fromisoformat(text)
    except ValueError:
        return None


class _Round:
    __slots__ = ("num", "receipts", "conclusions", "gate", "chain",
                 "awaiting_user", "dates")

    def __init__(self, num):
        self.num = num
        self.receipts = []
        self.conclusions = set()
        self.gate = None
        self.chain = None
        self.awaiting_user = False
        self.dates = []

    @property
    def is_nc(self):
        return "NEEDS_CHANGE" in self.conclusions

    @property
    def is_blocked(self):
        return "BLOCKED" in self.conclusions

    @property
    def is_pass(self):
        return bool(self.conclusions & set(_PASS_CONCLUSIONS))

    @property
    def fact_only(self):
        return bool(self.conclusions) and self.conclusions <= set(
            _FACT_ONLY_CONCLUSIONS)

    @property
    def line(self):
        return self.gate or self.chain or "unbound"

    @property
    def date(self):
        return max(self.dates) if self.dates else None


def _build_rounds(entries):
    """Group receipts into rounds; attribute lines by gate binding, then a
    non-canonical chain name, else ``"unbound"`` (N-2 priorities 1/2/4).

    The naming-sheet priority is gone with the escalation chain: no question
    list is read here any more (FIX-690 K2).
    """
    rounds = {}
    for entry in entries:
        num = _parse_round(entry)
        rnd = rounds.setdefault(num, _Round(num))
        rnd.receipts.append(entry)
        rnd.conclusions.add(_normalize(entry.get("conclusion")))
        if not rnd.gate and entry.get("gate"):
            rnd.gate = str(entry["gate"])
        if not rnd.chain and entry.get("chain"):
            chain = str(entry["chain"])
            if chain != _CANONICAL_CHAIN:
                rnd.chain = chain
        if entry.get("awaiting_user"):
            rnd.awaiting_user = True
        day = _day(entry.get("date"))
        if day is not None:
            rnd.dates.append(day)
    return rounds


def _lines_by_task(entries_by_task):
    lines = {}
    for task_id, entries in entries_by_task.items():
        rounds = _build_rounds(entries)
        grouped = {}
        for num in sorted(rounds):
            grouped.setdefault(rounds[num].line, []).append(rounds[num])
        lines[task_id] = grouped
    return lines


class _FuseOutcome:
    def __init__(self):
        # Kept as empty lists so Check 30's output contract stays uniform;
        # the escalation violations / warnings / disclosures are gone.
        self.violations = []
        self.warnings = []
        self.disclosures = []
        self.stats = {"lines": 0, "limit_hits": 0, "needs_change": 0}
        # FIX-664 B02 read-only instrumentation (no output keys): the
        # segment NEEDS_CHANGE count entering each round, and the count of
        # the segment still open at the line end.
        self.segment_nc = {}
        self.segment_final = {}
        self.v6_view = {}


def _count_line(out, line, rounds, m):
    """Walk one line's rounds and count NEEDS_CHANGE per segment.

    Segment boundaries (design §2.3/§3.7): a pass terminal closes the
    segment; a BLOCKED round closes it too (the line must switch approach
    there — a BLOCKED without ``awaiting_user`` IS a limit round).  An
    over-limit pass is an ordinary pass: it closes its segment and restarts
    the count (DEC-592 item 1 — the deleted V3E no longer exists).
    """
    nc = 0
    per_round = out.segment_nc.setdefault(line, {})
    out.stats["lines"] += 1
    for rnd in rounds:
        per_round[rnd.num] = nc
        if rnd.is_nc:
            out.stats["needs_change"] += 1
            if nc >= m:
                out.stats["limit_hits"] += 1
            nc += 1
        elif rnd.is_blocked:
            if not rnd.awaiting_user:
                out.stats["limit_hits"] += 1
            nc = 0
        elif rnd.is_pass:
            nc = 0
    out.segment_final[line] = nc


def evaluate_fuse(entries_by_task, *, max_rounds=3):
    """Count NEEDS_CHANGE per segment and expose Check 30's V6 view.

    ``v6_view[task]`` carries the latest NEEDS_CHANGE round and its segment
    count.  It is exposed even when that round reached the limit (K2R N/must
    fix 2): the retired V3 no longer reports the at-limit round, and a line
    whose best-effort trigger hook left no marker must still be seen — V6
    reports the stale round and stands down only when a valid path exit
    exists (Check 30's ``_v6_path_exit``).  No violations, warnings or
    disclosures are emitted here: the escalation face is retired.
    """
    out = _FuseOutcome()
    lines = _lines_by_task(entries_by_task)
    for task_id in sorted(lines):
        task_lines = lines[task_id]
        latest_round = None
        for line in sorted(task_lines):
            _count_line(out, line, task_lines[line], max_rounds)
            for rnd in task_lines[line]:
                if latest_round is None or rnd.num > latest_round.num:
                    latest_round = rnd
        if latest_round is None:
            continue
        if (latest_round.is_nc and not latest_round.is_blocked
                and latest_round.date is not None):
            entering = out.segment_nc.get(latest_round.line, {}).get(
                latest_round.num)
            if entering is not None:
                out.v6_view[task_id] = {
                    "latest_round": latest_round.num,
                    "count": entering + 1}
    return out


def segment_rework_state(governance_dir, task_id, gate, before_round, *,
                         ledger=None, max_rounds=3):
    """Read-only ``nc_before`` for one new round (segment counting).

    Kept as the segment-count reader behind the old instrumentation; the
    production limit judgment uses :func:`line_path_window` instead
    (FIX-690 K1: ``review_record`` and the reconciler call
    ``goal_bridge.review_path_window``).  A ledger that cannot be read
    yields 0 (this reader is additive; the fail-closed judgments live in
    Check 30's V7).
    """
    governance_dir = Path(governance_dir)
    if ledger is None:
        try:
            from checks.loop_receipts import checked_review_ledger
            ledger = checked_review_ledger(governance_dir.parent)
        except (OSError, ValueError):
            return 0
    entries = []
    for event in (ledger.events if ledger is not None else ()):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload") or {}
        if str(payload.get("task_id") or "") != str(task_id):
            continue
        binding = payload.get("loop_binding") or {}
        timestamp = event.get("timestamp")
        entry = {
            "id": payload.get("review_id"),
            "task_ref": task_id,
            "registered_round": payload.get("round"),
            "conclusion": payload.get("verdict"),
            "date": str(timestamp)[:10] if timestamp else None,
        }
        if binding.get("gate"):
            entry["gate"] = str(binding["gate"])
        if payload.get("awaiting_user"):
            entry["awaiting_user"] = True
        entries.append(entry)
    out = evaluate_fuse({task_id: entries}, max_rounds=max_rounds)
    per_round = out.segment_nc.get(gate) or {}
    for num in sorted(per_round):
        if num >= before_round:
            return per_round[num]
    return out.segment_final.get(gate, 0)


def line_path_window(task_id, gate, *, governance_dir, line_paths=(),
                     before_round=None, max_rounds=None):
    """FIX-690 §3.7 — one line's review-path rework window (shared).

    Delegates to K1's ``goal_bridge.review_path_window`` — the single
    counting implementation used by the registration entry, the reconciler
    and ``review-record`` — so Check 30's V7 never keeps a second rule.
    ``gate=""`` judges the task-level line (all of the task's rounds).  A
    ledger or runtime that cannot be read comes back as
    ``{"ok": False, "result": "no_conclusion"}`` (N-32).
    """
    from goal_bridge import review_path_window
    return review_path_window(task_id, gate, governance_dir=governance_dir,
                              line_paths=line_paths,
                              before_round=before_round,
                              max_rounds=max_rounds)


def line_review_rounds(task_id, gate, *, governance_dir):
    """One line's review rounds with their ledger timestamps (Check 30 V7d).

    The line attribution is K1's single rule (K-01/K-05): the helpers are
    imported from ``goal_bridge``, never copied here.  ``gate=""`` returns
    the task's rounds.  A ledger or runtime that cannot be read raises
    ``ValueError``/``OSError`` — the caller reports "no conclusion".
    """
    from checks.loop_receipts import checked_review_ledger
    from goal_bridge import (_review_event_bound_gate, _review_event_line_key,
                             _review_event_observed_unit,
                             _review_round_number, _runtime_unit_gate_views,
                             line_key_for)
    wanted = line_key_for(task_id, gate) if gate else None
    ledger = checked_review_ledger(Path(governance_dir).parent)
    unit_views = None
    rows = []
    for event in ledger.events:
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        needs_mapping = (not _review_event_bound_gate(payload)
                         and bool(_review_event_observed_unit(payload)))
        if needs_mapping and unit_views is None:
            unit_views = _runtime_unit_gate_views(governance_dir)
        line_key = _review_event_line_key(payload, unit_views or {})
        if wanted is not None:
            if line_key != wanted:
                continue
        elif str(payload.get("task_id") or "") != str(task_id):
            continue
        round_n = payload.get("round")
        if type(round_n) is not int:
            round_n = _review_round_number(payload.get("review_id"))
            round_n = round_n if round_n is not None else 0
        rows.append({
            "round": round_n,
            "review_id": payload.get("review_id"),
            "verdict": str(payload.get("verdict") or "").strip().upper(),
            "timestamp": event.get("timestamp"),
        })
    rows.sort(key=lambda item: (item["round"], str(item["review_id"] or "")))
    return rows
