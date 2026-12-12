"""FIX-657: review-segment fuse — escalation/acceptance-record judgment.

Read-only face of behavior-protocol.md M7.4 step 4.6「轮次计数与归属」(C3,
C5, N-1..N-12): segments a review line at pass terminals and chain-valid
BLOCKED rounds, counts NEEDS_CHANGE rework per segment (limit M from the
registry ``review_segment_fuse.max_rework_rounds``), and checks the
escalation / user-acceptance records required once a line reached its fuse
(DEC-541 item 3, DEC-545..DEC-551).

Boundaries (REL-111 design, addendum-1 §11.2):
  * pure computation plus read-only collection — no writes, no imports of
    ``review_domain``;
  * roots are supplied by the caller (``check_review_closure``);
  * fixture path: ``check_review_closure(review_sequence=..., escalation_records=...)``
    never touches live originals;
  * every original is read at most once per full check (reading discipline,
    addendum-2 §3.2); unreadable originals surface as an explicit
    「无法核对」 violation on judged segments, never a silent skip;
  * different-root evidence (B1) reads nothing live: judged segments get the
    无法核对 face, disclosure candidates stay WARN plus one ADVISORY.

Verdict table (addendum-2 §7.3 as corrected by addendum-3 §1.2): segments
end at pass terminals (row 1, or row 2(a) accepted over-limit pass), at
post-fuse chain-valid BLOCKED rounds (rows 5/6/8), or at the line end; an
accepted-degraded pass also closes the whole line (N-12, row 3). Pre-limit
BLOCKED continuations only hint (rows 9/10). Segments whose terminal round
predates ``FIX657_ESCALATION_RECORD_EFFECTIVE_DATE`` are disclosed (row 13),
not judged.
"""

import hashlib
import re
from datetime import date, datetime, timedelta
from pathlib import Path

__all__ = [
    "FIX657_ESCALATION_RECORD_EFFECTIVE_DATE",
    "accepted_degraded_line",
    "load_segment_fuse_limit",
    "evaluate_fuse",
    "segment_rework_state",
]

# DEC-546: the day after the planned merge — set at dispatch. Segments whose
# terminal round is dated before this day are disclosed (row 13), not judged.
# DEC-561: the value is provisionally the day after the re-estimated merge day
# (2026-12-17). Re-check it once before the freeze candidate per DEC-546; if
# the re-check day is no longer earlier than the expected merge day, move the
# constant to the new merge day plus one and update every document and test.
FIX657_ESCALATION_RECORD_EFFECTIVE_DATE = date(2026, 12, 18)

FUSE_FALLBACK_LIMIT = 3  # REVIEW_MAX_ROUNDS fallback (registry unreadable)

_PASS_CONCLUSIONS = ("APPROVED", "APPROVED_WITH_NOTES")
_FACT_ONLY_CONCLUSIONS = ("ABORTED", "UNKNOWN")
_CANONICAL_CHAIN = "canonical"

_DEGRADED_FIRST = "按降级收下、不再返工"
_NON_DEGRADED_FIRST = ("您介入定方向", "拆小后重做并重新送审")
_DEGRADED_SECOND = "接受降级"
_NON_DEGRADED_SECOND = "不接受"

_PARK_HOWTO = (
    "Follow M5.6「停放怎么落」: register the BLOCKED receipt (clause 2 while "
    "the unit is still open; the clause 4 observation receipt once the "
    "runtime has blocked it) and question-batch new (shape F-02, refs "
    "task/unit/gate/trigger_review=REVIEW-{task}-R{round})")

# Originals a disclosure's disposition state depends on (addendum-2 §3.2,
# §5.1): only the decision snapshot and the question list mark a disclosure
# 「处置状态未核对」— an unreadable event log or runtime record does not.
_DISPOSITION_KINDS = ("decisions", "questions")

# Explanatory disclosure categories (addendum-2 §3.3): ADVISORY rows that
# explain a judgment input, never a stock-segment candidate. They do not
# merge (addendum-4 §4 E7).
_EXPLANATORY_CATEGORIES = frozenset(
    ("resume_fallback", "unit_history_unverified", "roots_differ",
     "disclosure_unverified"))

# Sentinel returned by _check_recovery: the recovery sub-item could not be
# VERIFIED (4d last sentence — the event log and the runtime record are both
# unreadable), which is neither "record missing" nor "record complete".
_RECOVERY_UNVERIFIABLE = object()

# Sentinel returned by _validate_acceptance when a judged over-limit pass
# cannot be verified because its originals are unavailable (ruling R4 general
# rule: handled in place by the walk, never via a lingering outcome flag).
_UNVERIFIABLE = object()


def _unverified_disposition_kinds(records):
    """Unreadable originals a disclosure's disposition state depends on:
    sorted ``(kind, reason)`` pairs limited to ``_DISPOSITION_KINDS``."""
    return sorted((kind, why) for kind, why in (records.unreadable or {}).items()
                  if kind in _DISPOSITION_KINDS)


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


def _ts(value):
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _day(value):
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _seconds(ts):
    return ts.replace(microsecond=0) if ts is not None else None


class _Round:
    __slots__ = ("num", "receipts", "conclusions", "gate", "chain", "unit",
                 "awaiting_user", "dates", "ledger_ts", "sheet_gate")

    def __init__(self, num):
        self.num = num
        self.receipts = []
        self.conclusions = set()
        self.gate = None
        self.chain = None
        self.unit = None
        self.awaiting_user = False
        self.dates = []
        self.ledger_ts = None
        self.sheet_gate = None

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
        return self.gate or self.chain or self.sheet_gate or "unbound"

    @property
    def date(self):
        return max(self.dates) if self.dates else None

    def blocked_receipt(self):
        for receipt in self.receipts:
            if _normalize(receipt.get("conclusion")) == "BLOCKED":
                return receipt
        return self.receipts[0] if self.receipts else {}

    def pass_receipt(self):
        for receipt in self.receipts:
            if _normalize(receipt.get("conclusion")) in _PASS_CONCLUSIONS:
                return receipt
        return self.receipts[0] if self.receipts else {}


def _build_rounds(entries, sheets_getter):
    """Group receipts into rounds; attribute lines per N-2 (verified machine
    binding -> FIX-392 chain -> naming sheet's refs.gate -> unbound).

    The question list is read only for line attribution, and only when some
    round has neither a gate binding nor a non-canonical chain name AND
    contains a BLOCKED receipt (N-2 third priority; addendum-5 §3.2 exception
    to the read trigger). When the question list cannot be read, such a round
    falls to the ``"unbound"`` line (N-2 last priority).

    FIX-680: the mapping below is consistent with the current N-2 wording
    (the read trigger depends on an unbound BLOCKED round; a sheet naming
    such a BLOCKED round also attributes the other unbound rounds it names,
    including non-BLOCKED ones) and the mapping stays as ruled (architect
    ruling R3, Q3). The known-deviations table in ``impl-report.md`` (R2 row)
    points back here.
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
        if not rnd.unit and entry.get("unit"):
            rnd.unit = str(entry["unit"])
        if entry.get("awaiting_user"):
            rnd.awaiting_user = True
        day = _day(entry.get("date"))
        if day is not None:
            rnd.dates.append(day)
        ts = _ts(entry.get("ledger_ts"))
        if ts is not None:
            rnd.ledger_ts = (ts if rnd.ledger_ts is None
                             else min(rnd.ledger_ts, ts))
    named = None
    if any(not rnd.gate and not rnd.chain and rnd.is_blocked
           for rnd in rounds.values()):
        sheets = sheets_getter() if callable(sheets_getter) \
            else (sheets_getter or [])
        named = {}
        for sheet in sheets or []:
            refs = sheet.get("refs") or {}
            for key in ("trigger_review", "escalation_record"):
                target = refs.get(key)
                if target and target not in named:
                    named[target] = sheet
    if named:
        for rnd in rounds.values():
            if rnd.gate or rnd.chain:
                continue
            for receipt in rnd.receipts:
                sheet = named.get(str(receipt.get("id") or ""))
                if sheet is not None:
                    gate = (sheet.get("refs") or {}).get("gate")
                    if gate:
                        rnd.sheet_gate = str(gate)
                        break
    return rounds


def _lines_by_task(entries_by_task, sheets_getter):
    lines = {}
    for task_id, entries in entries_by_task.items():
        rounds = _build_rounds(entries, sheets_getter)
        grouped = {}
        for num in sorted(rounds):
            rnd = rounds[num]
            grouped.setdefault(rnd.line, []).append(rnd)
        lines[task_id] = grouped
    return lines


class _Records:
    """Lazy, single-read access to the four originals (addendum-2 §3.2).

    ``roots_differ`` short-circuits every live read (B1): nothing is read and
    every records-dependent judgment degrades per §3.2 as corrected by
    addendum-3 §3.
    """

    def __init__(self, fixture=None, governance_dir=None, project_root=None,
                 read_counters=None, roots_differ=False):
        self.fixture = fixture or {}
        self.governance_dir = governance_dir
        self.project_root = project_root
        self.counters = read_counters if read_counters is not None else {}
        self.unreadable = dict(self.fixture.get("unreadable") or {})
        self.roots_differ = bool(self.fixture.get("roots_differ")
                                 or roots_differ)
        self._questions = None
        self._decisions = None
        self._events = None
        self._runtime_loaded = False
        self._runtime = None
        self._resolution = {}

    def _count(self, kind):
        self.counters[kind] = self.counters.get(kind, 0) + 1

    def _roots_blocked(self):
        # B1: different roots -> do not read any original. The fixture path
        # declares roots_differ explicitly to simulate the shape.
        return self.roots_differ

    @property
    def questions(self):
        if self._questions is None:
            self._questions = self._load_questions()
        return self._questions

    def _load_questions(self):
        if self._roots_blocked():
            self.unreadable.setdefault(
                "questions", "evidence and governance dir have different roots")
            return None
        if "questions" in self.unreadable:
            return None
        if "questions" in self.fixture:
            self._count("questions")
            return list(self.fixture.get("questions") or [])
        if self.governance_dir is None:
            return []
        try:
            from question_batch import _load
            path = self.governance_dir / "pending-questions.json"
            if not path.exists():
                self._count("questions")
                return []
            self._count("questions")
            data = _load(path)
            return list((data or {}).get("items") or [])
        except Exception:
            self.unreadable.setdefault(
                "questions", "pending-questions.json unreadable")
            return None

    @property
    def decisions(self):
        if self._decisions is None:
            self._decisions = self._load_decisions()
        return self._decisions

    def _load_decisions(self):
        if self._roots_blocked():
            self.unreadable.setdefault(
                "decisions", "evidence and governance dir have different roots")
            return None
        if "decisions" in self.unreadable:
            return None
        if "decisions" in self.fixture:
            self._count("decisions")
            return list(self.fixture.get("decisions") or [])
        if self.governance_dir is None:
            return []
        try:
            from decision_repository import (MD_FILE_NAME, JSON_STORE_FILE,
                                             load_authority, read_snapshot)
            self._count("decisions")
            authority = load_authority(self.governance_dir)
            backend = authority.get("backend")
            target = (self.governance_dir / MD_FILE_NAME if backend == "md"
                      else self.governance_dir / JSON_STORE_FILE)
            if not target.exists():
                return []  # §3.2 step 2: no records, no lock dir
            snapshot = read_snapshot(self.governance_dir)
            return list(snapshot.get("records") or [])
        except FileNotFoundError:
            return []
        except Exception:
            self.unreadable.setdefault(
                "decisions", "decision snapshot unreadable")
            return None

    @property
    def events(self):
        if self._events is None:
            self._events = self._load_events()
        return self._events

    def _load_events(self):
        if self._roots_blocked():
            self.unreadable.setdefault(
                "events", "evidence and governance dir have different roots")
            return None
        if "events" in self.unreadable:
            return None
        if "events" in self.fixture:
            self._count("events")
            return list(self.fixture.get("events") or [])
        if self.project_root is None:
            return None  # fixture path without an events face: 4d applies
        try:
            import loop_event_log
            path = loop_event_log.default_log_path(self.project_root)
            if not path.is_file():
                # 4d: a missing event log counts as unreadable -> runtime
                self.unreadable.setdefault(
                    "events", "loop-event-log.jsonl missing")
                return None
            self._count("events")
            errors = []
            events = loop_event_log._read_event_file(path, errors=errors)
            if errors:
                self.unreadable.setdefault(
                    "events", "loop-event-log.jsonl: " + "; ".join(errors[:2]))
                return None
            return events
        except OSError as exc:
            self.unreadable.setdefault(
                "events", "loop-event-log.jsonl unreadable: %s" % exc)
            return None

    def runtime_for(self, unit_id):
        if not self._runtime_loaded:
            self._runtime_loaded = True
            self._runtime = self._load_runtime()
        if not isinstance(self._runtime, dict):
            return None
        units = self._runtime.get("units") or {}
        unit = units.get(unit_id)
        if isinstance(unit, dict):
            return unit
        return self._runtime if unit_id in self._runtime else None

    def _load_runtime(self):
        if self._roots_blocked():
            self.unreadable.setdefault(
                "runtime", "evidence and governance dir have different roots")
            return None
        if "runtime" in self.unreadable:
            return None
        if "units" in self.fixture:
            self._count("runtime")
            return {"units": dict(self.fixture.get("units") or {})}
        if self.project_root is None:
            return None
        try:
            import loop_workflow
            path = loop_workflow.runtime_path(self.project_root)
            if not path.exists():
                self._count("runtime")
                return {}
            self._count("runtime")
            from loop_workflow import _payload
            return _payload(path)
        except Exception:
            self.unreadable.setdefault(
                "runtime", "flow-unit-runtime.json unreadable")
            return None

    def resolution_file(self, rel_path):
        """Returns (text, sha256_of_bytes) or None when unavailable."""
        if rel_path in self._resolution:
            return self._resolution[rel_path]
        fixture_files = self.fixture.get("resolution_files") or {}
        if rel_path in fixture_files:
            body = fixture_files[rel_path]
            raw = body if isinstance(body, bytes) else str(body).encode("utf-8")
            pair = (raw.decode("utf-8", "replace"),
                    hashlib.sha256(raw).hexdigest())
            self._count("resolution_files")
            self._resolution[rel_path] = pair
            return pair
        if self.project_root is None:
            self._resolution[rel_path] = None
            return None
        try:
            from pathlib import Path as _Path
            raw = (_Path(self.project_root) / rel_path).read_bytes()
        except OSError:
            self._resolution[rel_path] = None
            return None
        self._count("resolution_files")
        pair = (raw.decode("utf-8", "replace"), hashlib.sha256(raw).hexdigest())
        self._resolution[rel_path] = pair
        return pair


def _decider_is_user(decision):
    return "用户" in str(decision.get("decider") or "")


def _decision_text(decision):
    return " ".join([str(decision.get("content") or "")]
                    + [str(c) for c in (decision.get("cells") or [])])


def _decision_cites(decision, needle):
    return needle in _decision_text(decision)


def _answer_day(sheet):
    for event in sheet.get("history") or []:
        if event.get("result") == "answered":
            ts = _ts(event.get("at"))
            if ts is not None:
                return ts.date()
    return None


def _asked_before_answered(sheet):
    """Condition 2c (F4): answered only after a real, delivered ask."""
    last_asked = _ts(sheet.get("last_asked_at"))
    if last_asked is None:
        return False
    for event in sheet.get("history") or []:
        at = _ts(event.get("at"))
        if event.get("result") in ("not_sent", "host_cannot_ask") \
                and at is not None and at > last_asked:
            return False
        if event.get("result") == "answered" and at is not None \
                and at < last_asked:
            return False
    return True


def _selected_answer(answers, key):
    """The chosen label for one question (question_batch stores either a
    bare label string or ``{"selected": label}`` / ``{"free_text": ...}``)."""
    value = (answers or {}).get(key)
    if isinstance(value, dict):
        value = value.get("selected")
    return value


def _answered_non_degraded(sheet):
    answers = sheet.get("answers") or {}
    return (_selected_answer(answers, "1") in _NON_DEGRADED_FIRST
            and _selected_answer(answers, "2") == _NON_DEGRADED_SECOND)


def _answered_degraded(sheet):
    answers = sheet.get("answers") or {}
    return (_selected_answer(answers, "1") == _DEGRADED_FIRST
            and _selected_answer(answers, "2") == _DEGRADED_SECOND)


def _related_sheets(sheets, task_id, receipt_ids):
    """F5 §5.1: refs contain a receipt id or the task id; withdrawn excluded;
    at most three, receipt-named first, then registration descending."""
    named, related = [], []
    for sheet in sheets or []:
        if sheet.get("state") == "withdrawn":
            continue
        refs = sheet.get("refs") or {}
        values = [str(v) for v in refs.values() if isinstance(v, str)]
        if any(rid in values for rid in receipt_ids if rid):
            named.append(sheet)
        elif task_id and task_id in values:
            related.append(sheet)
    related.sort(key=lambda s: (s.get("registered_at") or ""), reverse=True)
    return (named + related)[:3]


def _line_receipts(ledger, task_id, gate):
    """FIX-664 §3.7.1 — one task's machine receipts on ``(task, gate)``.

    The line identity never includes the unit: every gate-bound receipt of
    the task on this gate belongs to the same line, whatever unit it bound.
    """
    receipts = []
    for event in (ledger.events if ledger is not None else ()):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload") or {}
        if str(payload.get("task_id") or "") != str(task_id):
            continue
        binding = payload.get("loop_binding") or {}
        if str(binding.get("gate") or "") != str(gate):
            continue
        receipts.append(payload)
    return receipts


def accepted_degraded_line(governance_dir, task_id, gate, ledger=None):
    """FIX-664 §3.7.2 — read-only: was ``(task, gate)`` closed by an accepted
    degraded delivery?

    Returns ``(sheet, decision)`` when the line is closed, ``None`` when no
    accepted-degraded sheet names the line, and ``(_UNVERIFIABLE, reason)``
    when the originals that decide it cannot be read (fail-closed — the
    caller refuses `degraded_line_unverified`, never passes by default).

    Line attribution follows the write-side identity: ``refs.gate`` must
    equal ``gate``; without it the sheet must name one of this line's
    gate-bound receipts (``trigger_review`` / ``escalation_record``). The
    sheet's ``refs.unit`` is deliberately NOT compared — the unit only binds
    the receipt.
    """
    governance_dir = Path(governance_dir)
    if ledger is None:
        try:
            from checks.loop_receipts import checked_review_ledger
            ledger = checked_review_ledger(governance_dir.parent)
        except (OSError, ValueError) as exc:
            return _UNVERIFIABLE, str(exc)
    line_ids = {str(payload.get("review_id") or "")
                for payload in _line_receipts(ledger, task_id, gate)}
    records = _Records(governance_dir=governance_dir,
                       project_root=governance_dir.parent)
    if records.questions is None:
        return _UNVERIFIABLE, (records.unreadable.get("questions")
                               or "pending-questions.json unreadable")
    candidates = []
    for sheet in records.questions:
        refs = sheet.get("refs") or {}
        if sheet.get("shape") != "F-02" or sheet.get("state") != "answered":
            continue
        if not _answered_degraded(sheet):
            continue
        if str(refs.get("task") or "") != str(task_id):
            continue
        if refs.get("gate"):
            if str(refs["gate"]) != str(gate):
                continue
        else:
            naming = {str(refs.get("trigger_review") or ""),
                      str(refs.get("escalation_record") or "")}
            if not (naming & line_ids):
                continue
        if not _asked_before_answered(sheet):
            continue
        answer_day = _answer_day(sheet)
        if answer_day is None:
            continue
        candidates.append((sheet, answer_day))
    if not candidates:
        return None
    if records.decisions is None:
        return _UNVERIFIABLE, (records.unreadable.get("decisions")
                               or "decision snapshot unreadable")
    closed = []
    for sheet, answer_day in candidates:
        for row in records.decisions or []:
            if not _decider_is_user(row):
                continue
            if not _decision_cites(row, sheet.get("id")):
                continue
            decide_day = _day(row.get("date"))
            if decide_day is None:
                continue
            if decide_day < answer_day - timedelta(days=1):
                continue
            closed.append((answer_day, decide_day, str(sheet.get("id")),
                           sheet, row))
            break
    if not closed:
        return None
    # §3.7.2 asks the message for the most recent accepted degraded receipt.
    closed.sort(key=lambda item: (item[0], item[1], item[2]))
    return closed[-1][3], closed[-1][4]


_REVIEW_TOKEN_RE = re.compile(r"REVIEW-[A-Z]+-\d+-R\d+(?:-[A-Z0-9]+)*")
_REOPEN_LINE_WORD = "重开审查线"


def _line_reopen_decision(governance_dir, sheet, accepted_decision,
                          new_review_id):
    """FIX-664 §3.7.2 — the explicit reopen decision for one new round.

    All conditions are required: a user decider; the accepted-degraded sheet
    id cited; the fixed word ``重开审查线``; the decision's complete
    ``REVIEW-…`` id set exactly ``{new_review_id}``; and a date not earlier
    than the accepted-degraded decision. Anything unreadable or ambiguous
    yields ``None`` (no reopen).
    """
    governance_dir = Path(governance_dir)
    accepted_day = _day((accepted_decision or {}).get("date"))
    sheet_id = str((sheet or {}).get("id") or "")
    if accepted_day is None or not sheet_id:
        return None
    records = _Records(governance_dir=governance_dir,
                       project_root=governance_dir.parent)
    if records.decisions is None:
        return None
    candidates = []
    for row in records.decisions or []:
        if not _decider_is_user(row):
            continue
        text = _decision_text(row)
        if _REOPEN_LINE_WORD not in text:
            continue
        if not _decision_cites(row, sheet_id):
            continue
        if set(_REVIEW_TOKEN_RE.findall(text)) != {new_review_id}:
            continue
        decide_day = _day(row.get("date"))
        if decide_day is None or decide_day < accepted_day:
            continue
        candidates.append(row)
    candidates.sort(key=lambda row: str(row.get("id") or ""))
    return candidates[0] if candidates else None


def _decision_release(records, task, b_receipt, b_round, missing,
                      used_decisions, *, segment_limit_reached):
    """FIX-671 §3.13.1 — first shape: a user decision row releases the
    post-limit BLOCKED V3E.

    Returns the decision row, or None. All conditions are required: the
    segment is post-limit; ``missing`` is exactly ``["unit resolution"]`` or
    ``["resolution file hash or citations"]``; a user decider; the decision
    cites a sheet naming this receipt (``refs`` carry its id or filename);
    the decision text carries the receipt id or filename; the date is not
    earlier than the receipt's; the row was not already used as this check's
    acceptance/chain decision; and its complete ``REVIEW-…`` id set is
    exactly ``{b_receipt id}`` (one decision releases at most one BLOCKED —
    extra ids never release). Multiple qualifying rows: lowest id first.
    """
    if not segment_limit_reached:
        return None
    if list(missing or []) not in (["unit resolution"],
                                   ["resolution file hash or citations"]):
        return None
    if records.decisions is None:
        return None
    b_id = str(b_receipt.get("id") or "")
    b_name = str(b_receipt.get("filename") or "")
    names = {value for value in (b_id, b_name) if value}
    if not names:
        return None
    # FIX-671 R1 P3-4: the date basis stays the ROUND date (the latest dated
    # receipt of the round), not the BLOCKED receipt's own date. A later
    # receipt in the same round therefore raises the bar for the release
    # decision — fail-closed (a decision dated between the BLOCKED receipt
    # and its round's later receipt does not release).
    b_day = b_round.date if b_round is not None else None
    if b_day is None:
        b_day = _day(b_receipt.get("date"))
    if b_day is None:
        return None
    related = []
    for sheet in records.questions or []:
        if sheet.get("shape") != "F-02":
            continue
        if sheet.get("state") == "withdrawn":
            continue
        refs = sheet.get("refs") or {}
        if str(refs.get("task") or "") != str(task):
            continue
        values = {str(v) for v in refs.values() if isinstance(v, str)}
        if values & names:
            sheet_id = str(sheet.get("id") or "")
            if sheet_id and sheet_id not in related:
                related.append(sheet_id)
    if not related:
        return None
    expected = {b_id or b_name}
    candidates = []
    for row in records.decisions or []:
        if not _decider_is_user(row):
            continue
        rid = str(row.get("id") or "")
        if not rid or rid in used_decisions:
            continue
        text = _decision_text(row)
        if not any(name in text for name in names):
            continue
        if not any(sheet_id in text for sheet_id in related):
            continue
        if set(_REVIEW_TOKEN_RE.findall(text)) != expected:
            continue
        decide_day = _day(row.get("date"))
        if decide_day is None or decide_day < b_day:
            continue
        candidates.append(row)
    candidates.sort(key=lambda row: str(row.get("id") or ""))
    return candidates[0] if candidates else None


class _LineCtx:
    __slots__ = ("task", "line", "rounds", "last_nc_id", "pass_ids",
                 "ledger_of", "pending_decision", "out", "advisories")

    def __init__(self, task, line, rounds):
        self.task = task
        self.line = line
        self.rounds = rounds
        self.last_nc_id = None
        self.pass_ids = set()  # unaccepted over-limit pass receipt ids (J1)
        self.ledger_of = {}
        self.pending_decision = None
        self.out = None
        self.advisories = []

    def build(self):
        for rnd in self.rounds:
            for receipt in rnd.receipts:
                rid = str(receipt.get("id") or "")
                if not rid:
                    continue
                ts = _ts(receipt.get("ledger_ts"))
                if ts is not None:
                    self.ledger_of[rid] = ts


def _trigger_receipt_id(sheet):
    """B3: the receipt named by refs.trigger_review, else escalation_record."""
    refs = sheet.get("refs") or {}
    return refs.get("trigger_review") or refs.get("escalation_record")


def _naming_sheet_for(records, task, b_receipt):
    """FIX-678 §3.15 — the F-02 sheet(s) naming this BLOCKED receipt.

    Withdrawn sheets never narrow the unit (same exclusion as
    ``_related_sheets``/``_decision_release``). Returns ``(sheet,
    ambiguous)``. ``sheet`` is the first naming sheet in question-list
    order; ``ambiguous`` is True when the naming sheets carry different
    non-empty ``refs.unit`` values — never guess a unit then.
    """
    names = {str(b_receipt.get("id") or ""),
             str(b_receipt.get("filename") or "")}
    names.discard("")
    sheets = []
    for sheet in records.questions or []:
        if sheet.get("state") == "withdrawn":
            continue  # FIX-678 R1 P3: withdrawn sheets never narrow the unit
        refs = sheet.get("refs") or {}
        if sheet.get("shape") != "F-02":
            continue
        if str(refs.get("task") or "") != str(task):
            continue
        named = {str(refs.get("trigger_review") or ""),
                 str(refs.get("escalation_record") or "")}
        if named & names:
            sheets.append(sheet)
    units = []
    for sheet in sheets:
        unit = str((sheet.get("refs") or {}).get("unit") or "")
        if unit and unit not in units:
            units.append(unit)
    if len(units) > 1:
        return None, True
    return (sheets[0] if sheets else None), False


def _check_recovery(b_receipt, b_round, ctx, records, missing, sheet,
                    continuation_ts, naming_sheet=None,
                    naming_ambiguous=False, segment_limit_reached=False,
                    judged=True):
    """F1 conditions 4a-4g for one BLOCKED receipt.

    FIX-678: the 4b recovery records are narrowed by the unit resolved from
    ``b_receipt["unit"]`` -> ``b_round.unit`` -> the naming sheet's
    ``refs.unit``. The 4a premise is unchanged: 4a(i) a verified machine
    binding, 4a(ii) a ``unit_blocked`` event naming this receipt (the trigger
    is never filtered by the sheet unit). When the unit stays unknown (no
    ``refs.unit``, or several naming sheets disagree), no candidate is
    scanned, nothing goes into ``missing`` and ``records_needed`` stays
    unset: ``unit_history_unverified`` is disclosed (ADVISORY before the
    limit, WARN after it) and the sub-item is skipped.

    Returns True when a recovery record was required (whatever the outcome),
    False when the sub-item was skipped — the 4a premise did not hold, or the
    unit could not be narrowed (the explanatory advisory is already
    disclosed).
    """
    # 4g: record-only observation receipts never require a resume record.
    if b_receipt.get("awaiting_user") and not (b_receipt.get("gate")
                                               or b_receipt.get("unit")):
        return False
    bound_unit = b_receipt.get("unit") or b_round.unit
    sheet_unit = ""
    if not naming_ambiguous and naming_sheet is not None:
        sheet_unit = str((naming_sheet.get("refs") or {}).get("unit") or "")
    unit_id = bound_unit or sheet_unit or None
    premise = False
    if bound_unit:
        premise = True  # 4a(i): a verified machine binding carries the unit
    else:
        events = records.events
        if events:
            # 4a(ii): a unit_blocked event naming this receipt after its ts.
            b_name = str(b_receipt.get("filename")
                         or b_receipt.get("id") or "")
            b_ts = _seconds(_ts(b_receipt.get("ledger_ts"))) \
                or _seconds(b_round.ledger_ts)
            for event in events:
                if event.get("event_type") != "unit_blocked":
                    continue
                if str(event.get("evidence_ref") or "") not in (
                        b_name, b_receipt.get("id")):
                    continue
                ts = _seconds(_ts(event.get("timestamp")))
                if b_ts is None or ts is None or ts >= b_ts:
                    premise = True
                    break
        elif records.unreadable.get("events"):
            # 4a last sentence (addendum-2 §1.2/§1.3): no binding and the
            # event log is unreadable — skip the recovery sub-item and
            # disclose an explanatory ADVISORY. FIX-678: a sheet-derived
            # unit does not turn this into a verified requirement; without
            # any unit the metadata gap follows the N03 level (ADVISORY
            # before the limit, WARN after it).
            if sheet_unit:
                note = ("unit {0} is known only from the naming sheet's "
                        "refs.unit and the event log is unreadable ({1}); "
                        "could not confirm whether the unit was ever "
                        "blocked".format(sheet_unit,
                                         records.unreadable["events"]))
                level = "ADVISORY"
            else:
                note = ("no naming sheet with refs.unit or verified binding "
                        "and the event log is unreadable ({0}); cannot narrow "
                        "recovery by unit".format(
                            records.unreadable["events"]))
                level = "WARN" if segment_limit_reached else "ADVISORY"
            ctx_advisory(ctx, "unit_history_unverified", [b_receipt], note,
                         level=level, judged=judged)
            return False
    if not premise:
        return False
    if not unit_id:
        # FIX-678 §3.15: cannot narrow the recovery by unit — never guess.
        # Skip 4b, claim no missing item and set no records_needed (the
        # metadata gap is disclosed, not judged as V3U).
        if naming_ambiguous:
            note = ("multiple naming sheets with different units; cannot "
                    "narrow recovery by unit")
        else:
            note = ("no naming sheet with refs.unit; cannot narrow recovery "
                    "by unit")
        ctx_advisory(ctx, "unit_history_unverified", [b_receipt], note,
                     level="WARN" if segment_limit_reached else "ADVISORY",
                     judged=judged)
        return False
    events = records.events
    if events is None or not events:
        if events is None:
            # 4d: fall back to the runtime record's current resolution.
            runtime = records.runtime_for(str(unit_id)) if unit_id else None
            resolution = (runtime or {}).get("resolution")
            if isinstance(resolution, dict) and resolution.get("evidence"):
                ctx_advisory(ctx, "resume_fallback", [b_receipt],
                             "recovery judged from the runtime record's "
                             "current resolution; could not confirm it "
                             "corresponds to this BLOCKED")
                pair = records.resolution_file(
                    str(resolution.get("evidence")))
                if pair is None or pair[1] != resolution.get("sha256") \
                        or not str(resolution.get("actor") or "").strip():
                    missing.append("resolution file hash or citations")
                    return True
                text = pair[0]
                sheet_id = str((sheet or {}).get("id") or "")
                decision_id = str((ctx.pending_decision or {}).get("id") or "")
                if (sheet_id and sheet_id not in text) \
                        or (decision_id and decision_id not in text):
                    missing.append("resolution file hash or citations")
                    return True
                return True
            if records.unreadable.get("runtime"):
                # 4d last sentence (ruling R3 Q1): the event log and the
                # runtime record are both unreadable, so the recovery record
                # could not be VERIFIED — nothing goes into ``missing`` and
                # no flag is set here (the caller knows whether the segment
                # is judged).
                return _RECOVERY_UNVERIFIABLE
            missing.append("unit resolution")
            return True
        # Readable but empty: no resume event exists -> missing (4b).
        missing.append("unit resolution")
        return True
    # 4b (B2): shape filter first, then the earliest at/after B's ledger ts.
    b_ts = _seconds(_ts(b_receipt.get("ledger_ts"))) \
        or _seconds(b_round.ledger_ts)
    candidates = []
    for event in events:
        if unit_id and event.get("unit_id") != unit_id:
            continue
        if event.get("event_type") != "phase_enter" \
                or event.get("to_phase") != "plan":
            continue
        if not event.get("evidence_ref"):
            continue
        payload = event.get("payload") or {}
        if not all(key in payload for key in ("evidence", "sha256", "actor")):
            continue  # activation-shaped payloads never satisfy 4b (B2)
        ts = _seconds(_ts(event.get("timestamp")))
        if b_ts is not None and ts is not None and ts < b_ts:
            continue
        candidates.append((ts, event))
    if not candidates:
        missing.append("unit resolution")  # no loop resume event after B
        return True
    candidates.sort(key=lambda pair: (pair[0] is None, pair[0]))
    ev_ts, event = candidates[0]
    payload = event.get("payload") or {}
    rel = str(payload.get("evidence") or "")
    pair = records.resolution_file(rel) if rel else None
    if pair is None or pair[1] != payload.get("sha256") \
            or not str(payload.get("actor") or "").strip():
        missing.append("resolution file hash or citations")
        return True
    text = pair[0]
    sheet_id = str((sheet or {}).get("id") or "")
    decision_id = str((ctx.pending_decision or {}).get("id") or "")
    if (sheet_id and sheet_id not in text) \
            or (decision_id and decision_id not in text):
        missing.append("resolution file hash or citations")
        return True
    # 4c: the resume event must predate the continuation receipt's ledger ts.
    if ev_ts is not None and continuation_ts is not None \
            and ev_ts >= continuation_ts:
        missing.append("ordering")
    return True


def ctx_advisory(ctx, category, receipts, reason, level="ADVISORY",
                 judged=True):
    """Explanatory ADVISORY (resume_fallback / unit_history_unverified):
    lands in ``disclosures`` per addendum-1 §10.9, never in violations.

    FIX-678 §3.15: ``level`` may be ``"WARN"`` for the post-limit
    ``unit_history_unverified`` shape; ``_merge_disclosures`` then rebuilds
    the V3H warning line from the WARN disclosure.

    FIX-678 R2: ``judged`` carries the date/effective-derived fact of the
    segment (not merely ``segment_limit_reached``) so the WARN head can say
    whether the segment is judged; a post-limit pre-effective segment is not
    judged and must not be labelled as one.

    One line per (task, line, category, receipts) per check (ruling R3 Q6):
    the BLOCKED of a degraded tail is validated twice — in
    ``_judge_degraded_tail`` and again in the walk — and must not yield two
    identical ADVISORY rows.
    """
    key = (ctx.task, ctx.line, category,
           tuple(str(r.get("id") or "") for r in receipts))
    if ctx.out is not None:
        if key in ctx.out._advisory_keys:
            return
        ctx.out._advisory_keys.add(key)
        ctx.out.disclosures.append({
            "task": ctx.task, "line": ctx.line, "category": category,
            "receipts": [str(r.get("id") or "") for r in receipts],
            "level": level, "decision": "", "non_user_decisions": [],
            "sheets": [], "note": reason, "judged": bool(judged)})
        if level == "WARN":
            ctx.out.stats["disclosure_warn"] += 1
        else:
            ctx.out.stats["disclosure_advisory"] += 1
        if category == "resume_fallback":
            ctx.out.stats["resume_fallback"] += 1
    ctx.advisories.append({
        "category": category, "task": ctx.task, "line": ctx.line,
        "level": level,
        "receipts": [str(r.get("id") or "") for r in receipts],
        "reason": reason, "judged": bool(judged)})


def _validate_chain(b_receipt, b_round, ctx, records, line_has_later,
                    continuation_receipts, judged, need_decisions=True,
                    segment_limit_reached=False):
    """Conditions 1-5 for one BLOCKED receipt.

    ``segment_limit_reached`` only selects the FIX-678 ``unit_history_unverified``
    level (ADVISORY before the limit, WARN after it); it changes no other
    judgment. The post-limit walk passes True, the pre-limit walk and
    ``_judge_degraded_tail`` keep False.

    Returns ``(ok, missing, sheet, decision, ordering_failed)``. When a
    judged segment needs originals that are unavailable, sets
    ``ctx.out.records_needed`` and returns ``(False, None, None, None, False)``
    (``missing is None`` is the in-place unverifiable marker; ruling R4).

    Check order (ruling R5 Q1/Q3): the question list first — it is the one
    original the chain itself needs. The decision snapshot is touched ONLY
    inside the ``answered`` branch and only when ``need_decisions`` is true
    (pre-limit BLOCKED with no later rounds is row 10: its record
    requirement is "a naming sheet in any state", so it never reads the
    decision snapshot). ``records.decisions is None`` there means
    unverifiable when judged, a missing decision row (disclosure path) when
    not judged.
    """
    missing = []
    if judged and records.questions is None:
        ctx.out.records_needed = True
        return False, None, None, None, False
    if records.questions is None:
        return False, [], None, None, False
    named_ids = {x for x in (str(b_receipt.get("id") or ""),
                             str(ctx.last_nc_id or "")) if x}
    candidates = []
    for sheet in records.questions:
        refs = sheet.get("refs") or {}
        if sheet.get("shape") != "F-02":
            continue
        if str(refs.get("task") or "") != ctx.task:
            continue
        named = {x for x in (str(refs.get("trigger_review") or ""),
                             str(refs.get("escalation_record") or "")) if x}
        if not (named & named_ids) and not (named & ctx.pass_ids):
            continue  # condition 1 incl. the J1 arm (any unaccepted pass)
        if b_round.unit and refs.get("unit") and \
                str(refs.get("unit")) != b_round.unit:
            continue
        gate = b_round.gate or b_round.sheet_gate
        if gate and refs.get("gate") and str(refs.get("gate")) != gate:
            continue
        candidates.append(sheet)
    if not candidates:
        missing.append("F-02 sheet")
        return False, missing, None, None, False
    sheet = candidates[0]
    decision = None
    if sheet.get("state") == "answered":
        if not _asked_before_answered(sheet):
            missing.append("asked before answered")
            return False, missing, sheet, None, False
        if not _answered_non_degraded(sheet):
            missing.append("reopen authorization")
            return False, missing, sheet, None, False
        if need_decisions:
            if records.decisions is None:
                if judged:
                    ctx.out.records_needed = True
                    return False, None, None, None, False
                missing.append("decision row citing %s" % sheet.get("id"))
                return False, missing, sheet, None, False
            for row in records.decisions or []:
                if _decision_cites(row, sheet.get("id")) and _decider_is_user(row):
                    decision = row
                    break
            if decision is None:
                missing.append("decision row citing %s" % sheet.get("id"))
                return False, missing, sheet, None, False
            ctx.pending_decision = decision
            answer_day = _answer_day(sheet)
            decide_day = _day(decision.get("date"))
            if answer_day is not None and decide_day is not None and \
                    decide_day < answer_day - timedelta(days=1):
                missing.append("ordering")
                return False, missing, sheet, decision, True
            if line_has_later:
                for rnd in continuation_receipts:
                    day = rnd.date if hasattr(rnd, "date") else _day(rnd.get("date"))
                    if decide_day is not None and day is not None and \
                            day < decide_day:
                        missing.append("ordering")
                        return False, missing, sheet, decision, True
    elif line_has_later:
        missing.append("answered sheet (%s state %s)"
                       % (sheet.get("id"), sheet.get("state")))
        return False, missing, sheet, None, False
    # Condition 5 (B3): sheet registered not before the trigger receipt's
    # ledger timestamp; trigger = refs.trigger_review's receipt, else
    # refs.escalation_record's.
    trigger_ts = ctx.ledger_of.get(str(_trigger_receipt_id(sheet) or ""))
    registered = _ts(sheet.get("registered_at"))
    if trigger_ts is not None and registered is not None and \
            registered < trigger_ts:
        missing.append("ordering")
        return False, missing, sheet, decision, True
    # Condition 4 (F1): recovery record, only when the 4a premise holds.
    continuation_ts = None
    if continuation_receipts:
        first = continuation_receipts[0]
        continuation_ts = _seconds(first.ledger_ts if hasattr(first, "ledger_ts")
                                   else _ts(first.get("ledger_ts")))
    naming_sheet, naming_ambiguous = _naming_sheet_for(records, ctx.task,
                                                       b_receipt)
    recovery = _check_recovery(b_receipt, b_round, ctx, records, missing, sheet,
                               continuation_ts, naming_sheet=naming_sheet,
                               naming_ambiguous=naming_ambiguous,
                               segment_limit_reached=segment_limit_reached,
                               judged=judged)
    if recovery is _RECOVERY_UNVERIFIABLE:
        # 4d last sentence (ruling R3 Q1 items 1-3): "recovery record could
        # not be verified" is neither "chain holds" nor "chain does not
        # hold" — the return carries ``missing=None`` as the marker. The
        # unverifiable flag is set when judged ONLY (the closing V3U reports
        # it; an unjudged segment must not be marked unverifiable); an
        # unjudged segment goes on as chain-invalid (row 9/10 hint through
        # the row-13 date gate).
        ctx.out.recovery_unverified = True
        if judged:
            ctx.out.records_needed = True
        return False, None, sheet, decision, False
    if missing:
        return False, missing, sheet, decision, False
    return True, [], sheet, decision, False


def _validate_acceptance(p_receipt, task_id, records, judged, out):
    """Row 2(a) user acceptance record for an over-limit pass receipt.

    Returns ``(sheet, decision)`` when valid, ``(None, None)`` when invalid or
    unjudged-unverifiable, and ``_UNVERIFIABLE`` when a judged segment's
    originals are unavailable (handled in place by the walk; ruling R4).
    """
    unavailable = records.questions is None or records.decisions is None
    if judged and unavailable:
        out.records_needed = True
        return _UNVERIFIABLE
    if records.questions is None:
        return None, None
    for sheet in records.questions:
        refs = sheet.get("refs") or {}
        if sheet.get("shape") != "F-02":
            continue
        if str(refs.get("task") or "") != task_id:
            continue
        named = {x for x in (str(refs.get("trigger_review") or ""),
                             str(refs.get("escalation_record") or "")) if x}
        if str(p_receipt.get("id") or "") not in named:
            continue
        if sheet.get("state") != "answered" or not _answered_degraded(sheet):
            continue
        if not _asked_before_answered(sheet):
            continue
        answer_day = _answer_day(sheet)
        for row in records.decisions or []:
            if not _decision_cites(row, sheet.get("id")):
                continue
            if not _decider_is_user(row):
                continue
            decide_day = _day(row.get("date"))
            if answer_day is None or decide_day is None:
                continue
            if decide_day >= answer_day - timedelta(days=1):
                return sheet, row
    return None, None


class _FuseOutcome:
    def __init__(self):
        self.violations = []
        self.warnings = []
        self.disclosures = []
        self.advisories = []
        self.stats = {
            "judged_segments": 0, "date_exempt_segments": 0,
            "disclosure_candidates": 0, "disclosure_warn": 0,
            "disclosure_advisory": 0, "limit_hits": 0, "valid_chains": 0,
            "resume_fallback": 0, "unverified_reads": 0,
            "skipped_judgments": 0,
        }
        self.v6_view = {}
        self.records_needed = False
        self._roots_reported = False
        self._unverified_kinds = set()
        # FIX-664 B02 read-only instrumentation (no output keys): the
        # segment NEEDS_CHANGE count entering each round, and the count of
        # the segment still open at the line end. The write side consumes
        # only these to derive ``nc_before`` for the boundary guidance.
        self.segment_nc = {}
        self.segment_final = {}
        # FIX-671 §3.13.2: decision rows already used as this check's
        # acceptance record or chain decision. A row in this set never also
        # releases a post-limit BLOCKED V3E (one decision, one role).
        self.used_decisions = set()
        # Internal flags (never stats keys): a BLOCKED reached the
        # could-not-verify branch of the recovery sub-item in this check
        # (ruling R3 Q1/Q6); explanatory ADVISORY keys already issued
        # (ruling R3 Q6 — one line per task/line/category/receipts); per-task
        # multi-line attribution unverified flag set/cleared per task in
        # evaluate_fuse (ruling R4 Q2 / K3).
        self.recovery_unverified = False
        self._advisory_keys = set()
        self._attribution_unverified = False


def _fuse_unverified(out, records):
    """Emit the「无法核对」violation(s): one per original (addendum-2 §3.2,
    addendum-3 B1/B7), a single one for different roots (B1)."""
    if records.roots_differ:
        if not out._roots_reported:
            out._roots_reported = True
            out.violations.append({
                "rule": "V3U", "task_id": "",
                "reason": "[FAIL] escalation records could not be verified "
                          "(证据与治理目录不同根 / a different root: evidence "
                          "path and governance dir resolve to different "
                          "roots) — judged segment(s) unverified"})
            out.stats["unverified_reads"] += 1
        return
    for kind, reason in sorted((records.unreadable or {}).items()):
        if kind in out._unverified_kinds:
            continue
        out._unverified_kinds.add(kind)
        out.violations.append({
            "rule": "V3U", "task_id": "",
            "reason": "[FAIL] escalation records could not be verified "
                      "({0}) — judged segment(s) unverified".format(reason)})
        out.stats["unverified_reads"] += 1


def _disclosure_for(out, records, task, line, category, receipt_ids,
                    terminal_round):
    """Row 13 (addendum-4 §1): disclose a segment that is not judged —
    terminal round dated before the effective date, or with no parseable
    date at all (the WARN/note then carries ``date unknown``). Receipt ids
    are deduplicated on the disclosure line only (addendum-4 §2.2); the
    judgment input is NOT deduplicated."""
    seen = []
    for rid in receipt_ids:
        if rid and rid not in seen:
            seen.append(rid)
    receipt_ids = seen
    out.stats["date_exempt_segments"] += 1
    unknown = terminal_round is not None and terminal_round.date is None
    if unknown:
        out.stats["skipped_judgments"] += 1
    sheets = _related_sheets(records.questions or [], task, receipt_ids)
    decision = None
    non_user = []
    if records.decisions is not None:
        for row in records.decisions or []:
            text = _decision_text(row)
            if not any(rid in text for rid in receipt_ids if rid):
                continue
            if _decider_is_user(row) and any(
                    (s.get("id") or "") in text for s in sheets):
                decision = row
                break
        for row in records.decisions or []:
            if _decider_is_user(row):
                continue
            if any(rid in _decision_text(row) for rid in receipt_ids if rid):
                non_user.append(str(row.get("id") or ""))
    # 「处置状态未核对」trigger (ruling R3 Q1 item 6 / Q6): the unreadable
    # originals a disposition depends on, different roots, or a BLOCKED that
    # reached the could-not-verify branch of the recovery sub-item in this
    # check (internal flag, not a stats key).
    unverified = (records.roots_differ or bool(out.recovery_unverified)
                  or bool(_unverified_disposition_kinds(records)))
    if decision is not None:
        # J7: decision ids carry their own DEC- prefix in live data — splice
        # the stored id verbatim, never a second prefix.
        level, note = "ADVISORY", "disposition recorded: {0}（{1}）".format(
            str(decision.get("id") or ""),
            "、".join(str(s.get("id") or "") for s in sheets) or "-")
    else:
        level = "WARN"
        note = "ratification: none"
        if non_user:
            note += "; " + "、".join(non_user) + " 提及，仍待处置"
        if unverified:
            note += "; disposition unverified"
    if unknown:
        note += "; date unknown"
    out.disclosures.append({
        "task": task, "line": line, "category": category,
        "receipts": receipt_ids, "level": level,
        "decision": str(decision.get("id") or "") if decision else "",
        "non_user_decisions": non_user,
        "sheets": [str(s.get("id") or "") for s in sheets],
        "note": note, "date_unknown": unknown, "all_unknown": unknown,
    })
    out.stats["disclosure_candidates"] += 1
    if level == "WARN":
        out.stats["disclosure_warn"] += 1
        head = ("[WARN] segment of unknown date (not judged)" if unknown
                else "[WARN] historical segment before the escalation-record "
                     "effective date (not judged)")
        out.warnings.append({
            "rule": "V3H", "task_id": task,
            "reason": "{0}: {1} [line {2}] {3} — {4}. {5}".format(
                head, task, line, ", ".join(receipt_ids) or "-",
                category, note)})
    else:
        out.stats["disclosure_advisory"] += 1
    if records.roots_differ or out.recovery_unverified \
            or _unverified_disposition_kinds(records):
        # F3 的「不可读分级」第二级（addendum-2 §3/§4.4 末段）：只有披露
        # 候选需要这份原件时，披露行标注未核对，另给一条 ADVISORY——存量
        # 披露不因环境原因变红，与「存量不判」一致。
        if records.roots_differ:
            out.disclosures.append({
                "task": task, "line": line, "category": "roots_differ",
                "receipts": list(receipt_ids), "level": "ADVISORY", "decision": "",
                "non_user_decisions": [], "sheets": [],
                "note": "evidence and governance dir have different roots; "
                        "disposition state not checked"})
        else:
            pairs = _unverified_disposition_kinds(records)
            if out.recovery_unverified:
                # the recovery sub-item's own inputs (4a/4d)
                for kind in ("events", "runtime"):
                    why = (records.unreadable or {}).get(kind)
                    if why and all(kind != seen for seen, _w in pairs):
                        pairs.append((kind, why))
            reasons = "; ".join(
                "{0} unreadable ({1})".format(kind, why)
                for kind, why in sorted(pairs)) or \
                "escalation records unreadable"
            out.disclosures.append({
                "task": task, "line": line, "category": "disclosure_unverified",
                "receipts": list(receipt_ids), "level": "ADVISORY", "decision": "",
                "non_user_decisions": [], "sheets": [],
                "note": "original could not be read: " + reasons +
                        "; disposition state not checked"})
        out.stats["disclosure_advisory"] += 1


def _emit_segment_output(out, records, task, line, category, terminal_round,
                         emit, effective):
    """Route one segment output through the row-13 date gate (addendum-4 §1):
    judged segments emit; pre-effective-date segments and segments with no
    parseable date at all are disclosed instead (the undated carry ``date
    unknown``); ``emit`` runs only when the segment is judged.

    When the task's line attribution could not be verified (ruling R4 Q2/K3),
    judged outputs are withheld without counting ``judged_segments`` and
    ``out.records_needed`` is set so the closing V3U reports the unreadable
    question list; unjudged segments still disclose per row 13.
    """
    if terminal_round is None:
        if out._attribution_unverified:
            out.records_needed = True
            return False
        emit()
        return True
    day = terminal_round.date
    if day is None:
        _disclosure_for(out, records, task, line, category,
                        [str(r.get("id") or "")
                         for r in terminal_round.receipts],
                        terminal_round)
        return False  # 无日期：不判违规，照第 13 行披露（date unknown）
    if day < effective:
        _disclosure_for(out, records, task, line, category,
                        [str(r.get("id") or "")
                         for r in terminal_round.receipts],
                        terminal_round)
        return False
    if out._attribution_unverified:
        out.records_needed = True
        return False
    emit()
    return True


def _ordinal(n):
    return {1: "st", 2: "nd", 3: "rd"}.get(n, "th")


def _v3_not_escalated(task, line, fuse_num, m):
    return (
        "[V3] {0} [line {1}] R{2} is the {3}{4} NEEDS_CHANGE of its segment "
        "(max rework rounds {5}) — fuse reached; escalation missing: BLOCKED "
        "receipt, F-02 sheet. {6}"
        .format(task, line, fuse_num, m + 1, _ordinal(m + 1), m,
                _PARK_HOWTO.format(task=task, round=fuse_num)))


def _v3_continuation(task, line, fuse_num, post_nums):
    names = ", ".join("R%d" % n for n in post_nums)
    return (
        "[V3] {0} [line {1}] R{2} reached the fuse but the line went on to "
        "{3} with no BLOCKED escalation — further rework rounds are not "
        "allowed. {4} This clears as soon as a BLOCKED receipt is on this "
        "line; with a complete escalation chain only a late-escalation "
        "warning remains. Registering the BLOCKED receipt without an F-02 "
        "sheet keeps a V3E naming the missing item until the sheet exists"
        .format(task, line, fuse_num, names,
                _PARK_HOWTO.format(task=task, round=fuse_num)))


def _v3e_over_limit(task, line, pass_num, m):
    return (
        "[V3E] {0} [line {1}] R{2} APPROVED follows {3} NEEDS_CHANGE rounds "
        "(max rework rounds {4}) without a valid record — either escalate "
        "(register the BLOCKED receipt and an F-02 sheet answered 「您介入定"
        "方向」or「拆小后重做并重新送审」+「不接受」, refs.trigger_review="
        "REVIEW-{0}-R{2}) or ask the user whether to accept degraded "
        "delivery (F-02 answered 「按降级收下、不再返工」+「接受降级」); until "
        "one exists R{2} is not a pass terminal; this V3E clears once a "
        "complete escalation chain appears on this line"
        .format(task, line, pass_num, m + 1, m))


def _incomplete_shape(b_num, follower):
    if follower is not None:
        return ("R{0} BLOCKED is followed by R{1} but the escalation record "
                "is incomplete".format(b_num, follower))
    return ("R{0} BLOCKED is the latest round but the escalation record "
            "is incomplete".format(b_num))


def _v3e_incomplete(task, line, b_num, follower, missing):
    items = ", ".join(missing) or "records"
    return ("[V3E] {0} [line {1}] {2} — missing: {3}. Register: "
            "question-batch new (shape F-02; refs task/unit/gate/"
            "trigger_review=REVIEW-{0}-R{4})"
            .format(task, line, _incomplete_shape(b_num, follower), items,
                    b_num))


def _warn_v3e_released(task, line, b_num, follower, missing, decision):
    """FIX-671 §3.13.1 — the released form of ``_v3e_incomplete``: the same
    round and missing item, moved from violations to warnings and marked
    with the user decision that released it."""
    items = ", ".join(missing) or "records"
    return ("[WARN] {0} [line {1}] {2} — missing: {3}. released by {4} (user "
            "decision naming this receipt and a related sheet). Register: "
            "question-batch new (shape F-02; refs task/unit/gate/"
            "trigger_review=REVIEW-{0}-R{5})"
            .format(task, line, _incomplete_shape(b_num, follower), items,
                    (decision or {}).get("id"), b_num))


def _v3e_degraded_tail(task, line, post_nums, pass_receipt, sheet, decision):
    names = ", ".join("R%d" % n for n in post_nums)
    pass_label = "R%d" % _parse_round(pass_receipt) if pass_receipt else "-"
    return (
        "[V3E] {0} [line {1}] {2} are review rounds after the "
        "accepted-degraded pass {3} ({4}, {5} said no further rework) — new "
        "work needs a new task ID. This clears to a WARN once a complete "
        "escalation chain appears on this line, or a user decision row cites "
        "a related sheet and names these receipts"
        .format(task, line, names, pass_label,
                (sheet or {}).get("id") or "-",
                (decision or {}).get("id") or "-"))


def _warn_c5(task, p_receipt, sheet, decision):
    return {
        "rule": "V3", "task_id": task,
        "reason": "[WARN] {0} R{1} APPROVED beyond the fuse accepted as "
                  "degraded delivery by the user ({2}, {3})"
                  .format(task, _parse_round(p_receipt),
                          (sheet or {}).get("id"),
                          (decision or {}).get("id"))}


def _warn_late(task, line, b_num, fuse_num, between, sheet, decision):
    parts = "; ".join("R{0} {1}".format(r.num, "/".join(sorted(r.conclusions)))
                      for r in between)
    n = len(between)
    unit = "round" if n == 1 else "rounds"
    return {
        "rule": "V3", "task_id": task,
        "reason": "[WARN] {0} [line {1}] R{2} escalated {3} {4} late (fuse "
                  "at R{5}; rounds in between: {6}; {7}, {8})"
                  .format(task, line, b_num, n, unit, fuse_num, parts,
                          (sheet or {}).get("id") or "-",
                          (decision or {}).get("id") or "-")}


def _warn_hint(task, line, b_num, follower, sheet):
    if sheet is not None:
        return {
            "rule": "V3E", "task_id": task,
            "reason": "[WARN] {0} [line {1}] R{2} BLOCKED is followed by R{3} "
                      "while escalation sheet {4} is incomplete (state {5})"
                      .format(task, line, b_num, follower, sheet.get("id"),
                              sheet.get("state"))}
    return {
        "rule": "V3E", "task_id": task,
        "reason": "[WARN] {0} [line {1}] R{2} BLOCKED is followed by R{3} "
                  "with no escalation sheet naming it"
                  .format(task, line, b_num, follower)}


def _warn_latest(task, line, b_num):
    return {
        "rule": "V3E", "task_id": task,
        "reason": "[WARN] {0} [line {1}] R{2} BLOCKED is the latest round "
                  "with no escalation sheet".format(task, line, b_num)}


def _next_round_num(rounds, idx):
    for r in rounds[idx + 1:]:
        if not r.fact_only:
            return r.num
    return rounds[idx + 1].num if idx + 1 < len(rounds) else None


def _walk_line(out, records, task, line, rounds, m, effective, line_state):
    ctx = _LineCtx(task, line, rounds)
    ctx.out = out
    ctx.build()
    nc = 0
    fuse = None
    over_pass_round = None
    over_pass_receipt = None
    segment_v3e_reported = False
    i = 0
    n = len(rounds)

    # ``judged_segments`` (ruling R3 Q4, given wording):「`judged_segments`：
    # 受判、并且在段内走到过至少一个输出点的段数。输出点指按判定表会产生
    # V3、V3E、提示类 WARN（第 9、10 行）或记录有效类 WARN（晚升级、C5 接受
    # 降级、降级后续审的解除）的位置。第 1 行、链成立的第 9 行、不带晚升级
    # WARN 的第 2 行 (b) 与第 5、6、8 行没有输出点，不计；无法核对的受判段
    # 不计；一段只计一次。」
    # Counted by settling at each segment end: the output snapshot taken when
    # the segment starts (violations, plus the warnings whose rule is not
    # V3H — a disclosure line is not an output point) is compared at the
    # segment end and once more after the line-end output; it has changed
    # iff this segment reached an output point, and an output only ever
    # comes from a judged path.
    def outputs():
        return (len(out.violations),
                sum(1 for w in out.warnings if w.get("rule") != "V3H"))

    mark = outputs()

    def settle():
        nonlocal mark
        now = outputs()
        if now != mark:
            out.stats["judged_segments"] += 1
        mark = now

    def close_segment():
        nonlocal nc, fuse, over_pass_round, over_pass_receipt
        nonlocal segment_v3e_reported
        settle()
        nc = 0
        fuse = None
        over_pass_round = None
        over_pass_receipt = None
        ctx.pass_ids = set()
        segment_v3e_reported = False

    while i < n:
        rnd = rounds[i]
        entering = nc
        out.segment_nc.setdefault(line, {})[rnd.num] = entering
        ctx.pending_decision = None
        if rnd.is_nc:
            if entering >= m and fuse is None:
                fuse = rnd.num
                out.stats["limit_hits"] += 1
            nc += 1
            for receipt in rnd.receipts:
                if _normalize(receipt.get("conclusion")) == "NEEDS_CHANGE":
                    ctx.last_nc_id = str(receipt.get("id") or "")
        elif entering >= m and rnd.is_blocked and fuse is None:
            fuse = rnd.num  # row 8: the at-limit round is directly BLOCKED
            out.stats["limit_hits"] += 1
        if rnd.num == line_state.get("latest_num") and rnd.is_nc \
                and not rnd.is_blocked and fuse is None:
            line_state["v6_count"] = nc
        # --- accepted-degraded line closure (row 3 / N-12) ---
        if line_state.get("degraded_from") is not None \
                and line_state["degraded_from"] < rnd.num:
            post = [r for r in rounds[i:] if not r.fact_only]
            if post:
                _judge_degraded_tail(out, records, task, line, rounds, i, m,
                                     effective, line_state)
                # Row 3 judged once; the tail rounds carry on as a fresh
                # segment judged by the table (§2.2「其后的轮次自成一个新段，
                # 按本表判」).
                line_state["degraded_from"] = None
                line_state["degraded_released"] = False
                close_segment()
                continue
        # --- pass terminal faces (rows 1 and 2) ---
        if rnd.is_pass and not rnd.is_blocked:
            p_receipt = rnd.pass_receipt()
            if entering <= m:
                # Row 1: a legal pass is not a row-13 disclosure candidate
                # (architect ruling R1 item 1) — zero output on every date
                # side (addendum-4 §1: an undated legal pass counts nothing,
                # C3/E9-b); only the segment counters move.
                i += 1
                close_segment()
                continue
            judged = _judged(rnd, effective)
            acceptance = _validate_acceptance(p_receipt, task, records,
                                              judged, out)
            if acceptance is _UNVERIFIABLE:
                # General rule (ruling R4): a judged over-limit pass whose
                # acceptance record could not be verified ends its segment
                # here — no output, judged_segments unchanged, counters reset;
                # later rounds start a fresh segment, leaving nothing for the
                # line end to report.
                close_segment()
                i += 1
                continue
            sheet, decision = acceptance
            if decision is not None:
                # FIX-671 §3.13.2: remember the row's role — condition 5 of
                # the first-shape release skips decisions used here.
                out.used_decisions.add(str(decision.get("id") or ""))
            if sheet is not None:
                out.stats["valid_chains"] += 1
                # 2.1: the C5 accepted-degraded hint is a record-valid-class
                # output — only a judged segment emits it (never disclosed).
                if judged:
                    if out._attribution_unverified:
                        out.records_needed = True
                    else:
                        out.warnings.append(
                            _warn_c5(task, p_receipt, sheet, decision))
                line_state["degraded_from"] = rnd.num
                line_state["degraded_ctx"] = (p_receipt, sheet, decision)
                # The accepted-degraded pass closes its own segment here (its
                # C5 hint, when judged, is that segment's output point); the
                # tail rounds form the next one.
                close_segment()
                i += 1
                continue
            # Row 2: over-limit pass without a valid record — not a terminal
            # (C5); the segment continues until a chain-valid BLOCKED or the
            # line end (addendum-3 §1.2 row 2).
            over_pass_round = rnd
            over_pass_receipt = p_receipt
            for receipt in rnd.receipts:
                rid = str(receipt.get("id") or "")
                if rid:
                    ctx.pass_ids.add(rid)
            i += 1
            continue
        # --- BLOCKED faces (rows 5, 6, 8, 9, 10) ---
        # C1 (addendum-4 §3): before the limit a BLOCKED is judged strictly
        # on its own — 「到限与否、链是否成立，都不看同线后面的 BLOCKED」—
        # and after its row-9/row-10 output (or P10-b ordering V3E) the walk
        # CONTINUES FROM ITS NEXT ROUND, the later rounds counting and
        # judging as usual. After the limit every BLOCKED on the stretch is
        # chain-checked against ITS OWN later rounds (second para).
        if rnd.is_blocked:
            if fuse is None:
                j = i
                b_round = rounds[j]
                b_receipt = b_round.blocked_receipt()
                later_nonfact_j = [r for r in rounds[j + 1:]
                                   if not r.fact_only]
                judged = _judged(b_round, effective)
                # Ruling R4 Q1 (K2 / K2') + ruling R5 Q5(2) (J4a): decide
                # first whether this pre-limit BLOCKED needs originals at all
                # (later rounds on the line, or latest round without
                # awaiting_user, or — when the task's attribution could not
                # be verified — a non-latest BLOCKED whose real line may
                # carry later rounds), and whether it needs the decision
                # snapshot (only when later rounds follow). When judged,
                # unavailable, and not needing originals, emit nothing and do
                # not mark records_needed.
                needs = bool(later_nonfact_j) or (
                    not b_round.awaiting_user
                    and line_state.get("latest_num") == b_round.num) or (
                    out._attribution_unverified
                    and line_state.get("latest_num") != b_round.num)
                need_decisions = bool(later_nonfact_j)
                if judged and not needs and records.questions is None:
                    i = j + 1
                    continue
                ok, missing, sheet, decision, ordering = _validate_chain(
                    b_receipt, b_round, ctx, records, bool(later_nonfact_j),
                    later_nonfact_j[:1], judged,
                    need_decisions=need_decisions,
                    segment_limit_reached=False)
                if decision is not None:
                    out.used_decisions.add(str(decision.get("id") or ""))
                if ok:
                    # Chain-valid before the limit: the segment ends here
                    # legally (N-5) — zero output on every date side
                    # (ruling R1 item 1; addendum-4 §1: an undated chain
                    # closure counts nothing); only counters move.
                    # Row 10 (no later rounds AND the task's latest round) is
                    # not an escalation chain: its record requirement is only
                    # "a naming sheet in any state", so it does not count a
                    # valid chain (ruling R5 Q3/Q6).
                    is_row10 = (not later_nonfact_j
                                and line_state.get("latest_num")
                                == b_round.num)
                    if not is_row10:
                        out.stats["valid_chains"] += 1
                    i = j + 1
                    close_segment()
                    continue
                if missing is None and judged:
                    # General rule (ruling R4) & 4d last sentence (ruling R3
                    # Q1 item 2): a JUDGED BLOCKED whose required originals or
                    # recovery record could not be verified ends its segment
                    # here with no output — no V3E, no hint, valid_chains
                    # unchanged; the closing V3U reports it. Counters reset
                    # identically to a chain-valid closure and later rounds
                    # start a fresh segment.
                    close_segment()
                    i = j + 1
                    continue
                if over_pass_round is not None:
                    # C2: with an unresolved row-2 pass on the segment this
                    # BLOCKED produces nothing; the line-end V3E covers it.
                    i = j + 1
                    continue
                if ordering:
                    # P10-b: hard ordering failure -> one V3E naming THIS
                    # BLOCKED; the segment has reported, it reports no
                    # further violation (C1 first para). The flag means "this
                    # segment has already REPORTED a violation" (ruling R3
                    # Q5): set only when the V3E is really emitted — a
                    # disclosure does not set it — and it suppresses
                    # violations only, never the row 9/10 hints and the
                    # record-valid-class WARNs.
                    if not (segment_v3e_reported and judged):
                        if _emit_v3e_incomplete(out, records, task, line,
                                                rounds, j, missing, effective):
                            segment_v3e_reported = True
                    i = j + 1
                    continue
                if later_nonfact_j:
                    # Row 9: at most one hint for THIS BLOCKED; B 带
                    # awaiting_user 时无输出.
                    if not b_round.awaiting_user:
                        follower = _next_round_num(rounds, j)
                        _emit_segment_output(
                            out, records, task, line, "blocked_then_continued",
                            b_round,
                            (lambda sj=sheet, fj=follower, bj=b_round.num:
                             out.warnings.append(
                                 _warn_hint(task, line, bj, fj, sj))),
                            effective)
                    i = j + 1
                    continue
                # Row 10: pre-limit BLOCKED with no later rounds. J9
                # (addendum-4 §3 item 3): the "latest round" hint only when
                # this BLOCKED IS the task's latest round — otherwise no
                # table row applies and the fuse face stays silent.
                if (not b_round.awaiting_user and sheet is None
                        and line_state.get("latest_num") == b_round.num):
                    _emit_segment_output(
                        out, records, task, line, "blocked_then_continued",
                        b_round,
                        (lambda bj=b_round.num:
                         out.warnings.append(_warn_latest(task, line, bj))),
                        effective)
                i = j + 1
                continue
            # AFTER the limit (C1 second para): every BLOCKED on the stretch
            # is chain-checked against ITS OWN later rounds.
            blocked_idxs = [j2 for j2 in range(i, n) if rounds[j2].is_blocked]
            last_b = blocked_idxs[-1]
            results = []
            for j2 in blocked_idxs:
                b_round = rounds[j2]
                later_nonfact_j = [r for r in rounds[j2 + 1:]
                                   if not r.fact_only]
                res = _validate_chain(b_round.blocked_receipt(), b_round,
                                      ctx, records, bool(later_nonfact_j),
                                      later_nonfact_j[:1],
                                      _judged(b_round, effective),
                                      segment_limit_reached=True)
                if res[3] is not None:
                    out.used_decisions.add(str(res[3].get("id") or ""))
                results.append((j2, res))
            first_valid = next((r for r in results if r[1][0]), None)
            # General rule (ruling R4) & 4d last sentence (ruling R3 Q1 item
            # 2): a JUDGED BLOCKED whose required originals or recovery record
            # could not be verified (``missing is None``) ends its segment
            # here with no output — the closing V3U reports it — unless a
            # chain-valid BLOCKED comes first and ends the segment legally.
            # Counters reset identically to a chain-valid closure and the walk
            # restarts from its next round.
            unverifiable = next((r for r in results if r[1][1] is None
                                 and _judged(rounds[r[0]], effective)), None)
            if unverifiable is not None and (
                    first_valid is None or unverifiable[0] < first_valid[0]):
                close_segment()
                i = unverifiable[0] + 1
                continue
            if first_valid is not None:
                out.stats["valid_chains"] += 1
                j, (_ok, _missing, sheet, decision, _ordering) = first_valid
                # J8 / C1 second para: every chain-invalid BLOCKED before
                # the chain-valid one gets its OWN row-9 hint — at most one
                # per BLOCKED, each reading its later rounds from itself.
                for other_j, other in results:
                    if other_j >= j:
                        continue
                    if rounds[other_j].awaiting_user:
                        continue  # row 9: B 带 awaiting_user 时无输出
                    _o_ok, _o_missing, o_sheet, _o_dec, _o_ordering = other
                    follower = _next_round_num(rounds, other_j)
                    if follower is None:
                        continue  # row 9 needs a later round on this line
                    _emit_segment_output(
                        out, records, task, line, "blocked_then_continued",
                        rounds[other_j],
                        (lambda sj=o_sheet, fj=follower, bj=other_j:
                         out.warnings.append(
                             _warn_hint(task, line, bj, fj, sj))),
                        effective)
                # 2.1: the late-escalation hint is a record-valid-class
                # output — only a judged segment emits it (never disclosed).
                if _judged(rounds[j], effective):
                    between = [r for r in rounds
                               if fuse < r.num < rounds[j].num]
                    if between:
                        if out._attribution_unverified:
                            out.records_needed = True
                        else:
                            out.warnings.append(_warn_late(
                                task, line, rounds[j].num, fuse, between,
                                sheet, decision))
                # Chain-valid BLOCKED closes the segment legally (N-5):
                # zero output on every date side, no row-13 disclosure
                # (ruling R1 item 1; addendum-4 §1 undated chain closure
                # counts nothing); only counters move.
                i = j + 1
                close_segment()
                continue
            # No chain-valid BLOCKED on this stretch.
            if over_pass_round is not None:
                # C2: only the row-2 V3E; rows 4/7 (and 5/6/8) suppressed.
                i = last_b + 1
                break
            # 4d last sentence (ruling R3 Q1 item 3): an UNJUDGED BLOCKED
            # whose recovery record could not be verified goes on exactly
            # like a chain-invalid one — its row-9 / row-10 hint, through
            # the row-13 date gate it becomes a disclosure (zero violation).
            for other_j, other in results:
                if other[1] is not None or _judged(rounds[other_j], effective):
                    continue
                b_round = rounds[other_j]
                if b_round.awaiting_user:
                    continue
                follower = _next_round_num(rounds, other_j)
                if follower is not None:
                    _emit_segment_output(
                        out, records, task, line, "blocked_then_continued",
                        b_round,
                        (lambda sj=other[2], fj=follower, bj=b_round.num:
                         out.warnings.append(
                             _warn_hint(task, line, bj, fj, sj))),
                        effective)
                elif other[2] is None and \
                        line_state.get("latest_num") == b_round.num:
                    _emit_segment_output(
                        out, records, task, line, "blocked_then_continued",
                        b_round,
                        (lambda bj=b_round.num:
                         out.warnings.append(_warn_latest(task, line, bj))),
                        effective)
            # Post-fuse BLOCKED, none chain-valid: V3E for the earliest
            # VERIFIED chain-invalid one (配套规则「一份链成立的都没有，为最
            # 早的一份报 V3E」). A could-not-verify BLOCKED (``missing is
            # None``) does not take that place (ruling R3 Q1 item 4): a
            # judged one emits nothing, an unjudged one was disclosed above.
            # C1 first para: once the segment has reported a violation (a
            # P10-b ordering V3E earlier in the walk), it does not report
            # again — the flag suppresses a JUDGED V3E only, and is set
            # only when this V3E is really emitted (ruling R3 Q5).
            earliest = next((r for r in results if r[1][1] is not None), None)
            if earliest is not None and not (
                    segment_v3e_reported
                    and _judged(rounds[earliest[0]], effective)):
                j = earliest[0]
                b_round = rounds[j]
                missing = earliest[1][1]
                # FIX-671 §3.13.1 first shape: a user decision row may
                # release THIS BLOCKED — judged only, only when the chain is
                # not released (this branch is reached with no chain-valid
                # BLOCKED), and only for the two single-item missing shapes.
                release = None
                if _judged(b_round, effective) \
                        and not out._attribution_unverified:
                    release = _decision_release(
                        records, task, b_round.blocked_receipt(), b_round,
                        missing, out.used_decisions,
                        segment_limit_reached=True)
                if release is not None:
                    follower = None
                    for r in rounds[j + 1:]:
                        if not r.fact_only:
                            follower = r.num
                            break
                    out.warnings.append({
                        "rule": "V3E", "task_id": task,
                        "reason": _warn_v3e_released(
                            task, line, b_round.num, follower, missing,
                            release)})
                elif _emit_v3e_incomplete(out, records, task, line, rounds, j,
                                          missing, effective):
                    segment_v3e_reported = True
            i = last_b + 1
            break
        i += 1
    # Line end with an open segment.
    if segment_v3e_reported:
        pass  # this segment has already reported its violation (ruling R3 Q5)
    elif over_pass_round is not None:
        _emit_v3e_over(out, records, task, line, rounds, over_pass_round,
                       over_pass_receipt, m, effective)
    elif fuse is not None:
        blocked_after = any(r.is_blocked and r.num >= fuse for r in rounds)
        if not blocked_after:
            post = [r.num for r in rounds if r.num > fuse and not r.fact_only]
            fuse_round = next((r for r in rounds if r.num == fuse), None)
            terminal = rounds[-1] if post else fuse_round
            if post:
                _emit_segment_output(
                    out, records, task, line, "fuse_not_escalated", terminal,
                    (lambda fn=fuse, pn=post:
                     out.violations.append({
                         "rule": "V3", "task_id": task,
                         "reason": _v3_continuation(task, line, fn, pn)})),
                    effective)
            else:
                _emit_segment_output(
                    out, records, task, line, "fuse_not_escalated", terminal,
                    (lambda fn=fuse:
                     out.violations.append({
                         "rule": "V3", "task_id": task,
                         "reason": _v3_not_escalated(task, line, fn, m)})),
                    effective)
    # The line-end output (when any) belongs to the still-open segment.
    settle()
    # FIX-664 B02 instrumentation: the count a following round would enter
    # with (zero when every segment on the line has already closed).
    out.segment_final[line] = nc


def _judged(rnd, effective):
    return rnd.date is not None and rnd.date >= effective


def _emit_v3e_incomplete(out, records, task, line, rounds, idx, missing,
                         effective):
    """Emits the P10-b / post-fuse V3E for the BLOCKED round ``rounds[idx]``
    through the row-13 date gate; returns ``_emit_segment_output``'s result
    (True when the violation was emitted, False when it was disclosed)."""
    terminal = rounds[idx]
    follower = None
    for r in rounds[idx + 1:]:
        if not r.fact_only:
            follower = r.num
            break

    def emit():
        out.violations.append({
            "rule": "V3E", "task_id": task,
            "reason": _v3e_incomplete(task, line, terminal.num, follower,
                                      missing)})

    return _emit_segment_output(out, records, task, line,
                                "blocked_then_continued", terminal, emit,
                                effective)


def _emit_v3e_over(out, records, task, line, rounds, pass_round, p_receipt,
                   m, effective):
    def emit():
        out.violations.append({
            "rule": "V3E", "task_id": task,
            "reason": _v3e_over_limit(task, line, pass_round.num, m)})

    terminal = rounds[-1] if rounds else pass_round
    _emit_segment_output(out, records, task, line, "over_limit_pass",
                         terminal, emit, effective)


def _judge_degraded_tail(out, records, task, line, rounds, start, m,
                         effective, line_state):
    """Row 3: post-accepted-degraded rounds on the same line (N-12)."""
    post = [r for r in rounds[start:] if not r.fact_only]
    pass_receipt, sheet, decision = line_state.get("degraded_ctx",
                                                   ({}, None, None))
    terminal = post[-1]
    # Release (a): a chain-valid BLOCKED after the pass (user's new ruling).
    released = None
    unverifiable = False
    for rnd in post:
        if not rnd.is_blocked:
            continue
        sub_ctx = _LineCtx(task, line, rounds)
        sub_ctx.out = out
        sub_ctx.build()
        later = [r for r in rounds if r.num > rnd.num and not r.fact_only]
        ok, missing, got_sheet, got_decision, _ordering = _validate_chain(
            rnd.blocked_receipt(), rnd, sub_ctx, records, bool(later),
            later[:1], _judged(rnd, effective))
        if got_decision is not None:
            out.used_decisions.add(str(got_decision.get("id") or ""))
        if missing is None and _judged(rnd, effective):
            unverifiable = True
        if ok:
            released = (rnd, got_sheet, got_decision)
            break
    if released is not None:
        out.stats["valid_chains"] += 1
        rnd, got_sheet, got_decision = released
        pre = [r for r in post if r.num < rnd.num] or [rnd]
        names = ", ".join("R%d" % r.num for r in pre)
        # 2.1: the released-by-chain hint is a record-valid-class output —
        # only a judged segment emits it (never disclosed).
        if _judged(terminal, effective):
            if out._attribution_unverified:
                out.records_needed = True
            else:
                out.warnings.append({
                    "rule": "V3E", "task_id": task,
                    "reason": "[WARN] {0} {1} followed the accepted-degraded "
                              "pass {2}; released by the complete escalation "
                              "chain at R{3} ({4}, {5})".format(
                                  task, names,
                                  "R%d" % _parse_round(pass_receipt)
                                  if pass_receipt else "-", rnd.num,
                                  (got_sheet or {}).get("id"),
                                  (got_decision or {}).get("id"))})
        line_state["degraded_released"] = True
        return
    # Release (b): a user decision row citing a related sheet and naming the
    # post-pass receipts (§2.2 (b); same face as the F5 three conditions).
    receipt_ids = [str(r.get("id") or "") for rnd in post
                   for r in rnd.receipts]
    release = None
    if records.decisions is not None:
        related = _related_sheets(records.questions or [], task, receipt_ids)
        for row in records.decisions or []:
            if not _decider_is_user(row):
                continue
            text = _decision_text(row)
            if not any(rid in text for rid in receipt_ids if rid):
                continue
            if not any((s.get("id") or "") in text for s in related):
                continue
            release = row
            break
    if release is not None:
        names = ", ".join("R%d" % r.num for r in post)
        # 2.1: the released-by-decision hint — judged segments only.
        if _judged(terminal, effective):
            if out._attribution_unverified:
                out.records_needed = True
            else:
                out.warnings.append({
                    "rule": "V3E", "task_id": task,
                    "reason": "[WARN] {0} {1} followed the accepted-degraded "
                              "pass {2}; released by {3} (user decision "
                              "naming these receipts)".format(
                                  task, names,
                                  "R%d" % _parse_round(pass_receipt)
                                  if pass_receipt else "-",
                                  release.get("id"))})
        line_state["degraded_released"] = True
        return

    # 4d last sentence (ruling R3 Q1 item 5), same rule as the walk: a JUDGED
    # BLOCKED in the tail whose recovery record could not be verified is
    # reported by the closing V3U. The user decision above may still release
    # (it reads the decision snapshot only); without it the row-3 V3E is not
    # emitted.
    if unverifiable:
        return

    def emit():
        out.violations.append({
            "rule": "V3E", "task_id": task,
            "reason": _v3e_degraded_tail(
                task, line, [r.num for r in post], pass_receipt, sheet,
                decision)})

    _emit_segment_output(out, records, task, line, "degraded_then_continued",
                         terminal, emit, effective)


def _attribution_unverified(task_lines, records):
    """Ruling R4 Q2 (K3): True when line attribution for a multi-line task
    could not be verified against the question list — the task has more than
    one line, has at least one round with neither a gate binding nor a
    non-canonical chain name that contains a BLOCKED receipt, AND the question
    list is unavailable. Check the task shape first so unrelated tasks never
    trigger a question-list read."""
    if len(task_lines) <= 1:
        return False
    has_unbound_blocked = any(
        not rnd.gate and not rnd.chain and rnd.is_blocked
        for grouped in task_lines.values() for rnd in grouped)
    if not has_unbound_blocked:
        return False
    return records.questions is None


def evaluate_fuse(entries_by_task, records, *, effective_date=None,
                  max_rounds=3):
    """Judge every (task, line) segment; returns the Check-30 fuse face.

    ``effective_date`` defaults to the module constant at call time so a
    test can ``mock.patch.object(review_fuse,
    "FIX657_ESCALATION_RECORD_EFFECTIVE_DATE", ...)``.
    """
    effective = effective_date if effective_date is not None \
        else FIX657_ESCALATION_RECORD_EFFECTIVE_DATE
    out = _FuseOutcome()
    lines = _lines_by_task(entries_by_task, lambda: records.questions)
    for task_id in sorted(lines):
        task_lines = lines[task_id]
        all_rounds = [r for grouped in task_lines.values() for r in grouped]
        latest_num = max((r.num for r in all_rounds), default=-1)
        latest_round = None
        for grouped in task_lines.values():
            for rnd in grouped:
                if rnd.num == latest_num:
                    latest_round = rnd
        line_state = {"latest_num": latest_num, "degraded_from": None,
                      "degraded_ctx": ({}, None, None),
                      "degraded_released": False, "v6_count": None}
        attribution_unverified = _attribution_unverified(task_lines, records)
        out._attribution_unverified = attribution_unverified
        try:
            for line in sorted(task_lines):
                _walk_line(out, records, task_id, line, task_lines[line],
                           m=max_rounds, effective=effective,
                           line_state=line_state)
        finally:
            out._attribution_unverified = False
        # Ruling R5 Q5(3) (J4b): the V6 view is a judged-segment output too —
        # a task whose line attribution could not be verified must not emit
        # the misattributed V6.
        if attribution_unverified:
            continue
        if latest_round is not None and latest_round.is_nc \
                and not latest_round.is_blocked \
                and latest_round.date is not None \
                and line_state.get("v6_count") is not None \
                and line_state["v6_count"] <= max_rounds:
            out.v6_view[task_id] = {
                "latest_round": latest_round.num,
                "count": line_state["v6_count"]}
    # Records-dependent judgments may have been blocked by unreadable or
    # different-root originals: surface the「无法核对」face (B1/B7).
    if out.records_needed and (records.unreadable or records.roots_differ):
        _fuse_unverified(out, records)
    _merge_disclosures(out)
    return out


def _merge_disclosures(out):
    """Ruling R1 item 4: one disclosure line per (task, line, category) —
    receipts joined in first-seen order and deduplicated, the level the
    strictest (WARN beats ADVISORY). Explanatory ADVISORY rows
    (``_EXPLANATORY_CATEGORIES``) do not merge: each candidate passes
    through on its own line (addendum-4 §4 E7). The V3H warning lines are
    rebuilt from the merged WARN disclosures so the section output stays
    consistent. The statistics are NOT recomputed here (J3, addendum-4 §4):
    the disclosure counters count segments before the merge; only the
    ``disclosures`` list and the V3H lines are post-merge."""
    if not out.disclosures:
        return
    merged = {}
    final = []
    for d in out.disclosures:
        if d.get("category") in _EXPLANATORY_CATEGORIES:
            # addendum-4 E7: explanatory rows do not merge
            final.append(d)
            continue
        key = (d.get("task") or "", d.get("line") or "",
               d.get("category") or "")
        if key not in merged:
            merged[key] = {**d, "receipts": list(d.get("receipts") or [])}
            # J2: seed the note-group bookkeeping with THIS candidate's own
            # receipts (the merged list grows as further candidates join).
            merged[key].setdefault("_notes", [d.get("note") or ""])
            merged[key].setdefault("_note_receipts",
                                   [list(d.get("receipts") or [])])
            final.append(merged[key])
            continue
        cur = merged[key]
        for rid in d.get("receipts") or []:
            if rid and rid not in cur["receipts"]:
                cur["receipts"].append(rid)
        levels = {cur.get("level"), d.get("level")}
        cur["level"] = "WARN" if "WARN" in levels else "ADVISORY"
        if d.get("decision") and not cur.get("decision"):
            cur["decision"] = d["decision"]
        for nid in d.get("non_user_decisions") or []:
            if nid not in cur["non_user_decisions"]:
                cur["non_user_decisions"].append(nid)
        for sid in d.get("sheets") or []:
            if sid not in cur["sheets"]:
                cur["sheets"].append(sid)
        cur["date_unknown"] = bool(cur.get("date_unknown")) or \
            bool(d.get("date_unknown"))
        cur["all_unknown"] = bool(cur.get("all_unknown", True)) and \
            bool(d.get("date_unknown"))
        # J2: the merged note is grouped per candidate, each group prefixed
        # with that candidate's receipt ids, so a reader can tell which
        # receipts still await disposition when one candidate is already
        # dispositioned and another is not.
        cur["_notes"].append(d.get("note") or "")
        cur["_note_receipts"].append(list(d.get("receipts") or []))
    out.disclosures = final
    for d in out.disclosures:
        notes = d.pop("_notes", None)
        note_receipts = d.pop("_note_receipts", None)
        if notes and len(notes) > 1:
            groups = []
            for note, rids in zip(notes, note_receipts):
                prefix = ", ".join(rids) if rids else "-"
                groups.append("{0}: {1}".format(prefix, note))
            d["note"] = " | ".join(groups)
    # Rebuild the V3H warning lines from the merged WARN disclosures.
    out.warnings = [w for w in out.warnings if w.get("rule") != "V3H"]
    for d in out.disclosures:
        if d.get("level") == "WARN":
            if d.get("category") == "unit_history_unverified":
                # FIX-678 R2 P2-1: the WARN level is triggered by the
                # segment limit, but the judged fact comes from the segment
                # date vs the escalation-record effective date. Only a
                # judged segment gets the judged head; a post-limit
                # pre-effective segment is still not judged and must keep
                # the historical/not-judged head (row-13 wording).
                head = ("[WARN] review line cannot verify the unit history "
                        "(judged segment)" if d.get("judged")
                        else "[WARN] historical segment before the "
                             "escalation-record effective date (not judged)")
            else:
                # E7 merge rule: the "unknown date" head wording only when
                # ALL merged candidates are undated; otherwise the
                # effective-date wording (the note still carries
                # per-candidate `date unknown`).
                head = ("[WARN] segment of unknown date (not judged)"
                        if d.get("all_unknown")
                        else "[WARN] historical segment before the "
                             "escalation-record effective date (not judged)")
            out.warnings.append({
                "rule": "V3H", "task_id": d.get("task") or "",
                "reason": "{0}: {1} [line {2}] {3} — {4}. {5}".format(
                    head, d.get("task") or "", d.get("line") or "",
                    ", ".join(d.get("receipts") or []) or "-",
                    d.get("category") or "", d.get("note") or "")})
    # J3 / addendum-4 §4 statistics caliber: disclosure_candidates,
    # disclosure_warn and disclosure_advisory count SEGMENTS (pre-merge,
    # as accumulated in _disclosure_for); only the disclosures list and
    # the V3H warning lines are counted post-merge. No recompute here.
    out.stats.setdefault("disclosure_candidates", 0)
    out.stats.setdefault("disclosure_warn", 0)
    out.stats.setdefault("disclosure_advisory", 0)


def segment_rework_state(governance_dir, task_id, gate, before_round, *,
                         ledger=None, max_rounds=3):
    """FIX-664 §3.7.3 — read-only ``nc_before`` for one new round.

    Builds the Check-30 entries from the ledger's ``review_recorded`` events
    and runs the SAME ``evaluate_fuse`` walk (no forked counter). The new
    round is not in the ledger yet, so the answer is the entering count of
    the first existing round ``>= before_round`` or, when no such round
    exists, the count of the segment still open at the line end. A ledger
    that cannot be read yields 0 (the boundary hint is additive; the
    fail-closed judgments live in rule 1).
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
            "ledger_ts": timestamp,
        }
        if binding.get("gate"):
            entry["gate"] = str(binding["gate"])
        if binding.get("unit"):
            entry["unit"] = str(binding["unit"])
        if payload.get("awaiting_user"):
            entry["awaiting_user"] = True
        entries.append(entry)
    records = _Records(governance_dir=governance_dir,
                       project_root=governance_dir.parent)
    out = evaluate_fuse({task_id: entries}, records, max_rounds=max_rounds)
    per_round = out.segment_nc.get(gate) or {}
    for num in sorted(per_round):
        if num >= before_round:
            return per_round[num]
    return out.segment_final.get(gate, 0)
