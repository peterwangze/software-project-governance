"""Resolve formal review identities from raw events and project originals."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re

from archive_indexing import evidence_archive_files
from authority_ledger import obligation_key
from delivery_acceptance import _project_path, _regular_stat


_FIELD = re.compile(r"- ([a-z_0-9]+): (.*)")
_VERDICT = re.compile(r"\*\*审查结论\*\*: \*\*([A-Z_]+)\*\*")
_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_BACKUP = re.compile(r"previous record preserved at (.+\.pre-\d{8}T\d{12}\.md)")
_OID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
# FEAT-125's file-binding writer printed G11 on every evidence row. FEAT-130
# (dec08904cc89) introduced native gate labels on 2026-11-20 at 17:28:51 UTC.
_NATIVE_GATE_INTRODUCED = datetime(2026, 11, 20, 17, 28, 51, tzinfo=timezone.utc)
_FILE_BINDING_EVENT_FIELDS = frozenset({
    "review_id", "task_id", "round", "verdict", "reviewer", "report_path",
    "report_sha256", "commit", "worktree", "bindings", "scope",
})


def _legacy_file_binding_payload(entry):
    """True for the pre-native payload shape, with or without FIX-686 line markers.

    FIX-720 adds an optional ``path_window`` anchor to new review_recorded
    payloads; its presence does not change the legacy file-binding shape
    compatibility of the remaining keys.
    """
    from review_record import LINE_MARKER_FIELDS, RECORD_ONLY_LINE_KIND
    keys = set(entry.keys()) - {"path_window"}
    return keys == _FILE_BINDING_EVENT_FIELDS or (
        keys == _FILE_BINDING_EVENT_FIELDS | frozenset(LINE_MARKER_FIELDS)
        and entry.get("line_kind") == RECORD_ONLY_LINE_KIND)


@dataclass(frozen=True)
class ReviewIdentity:
    task: str
    round: int
    reviewer: str
    filename: str


@dataclass(frozen=True)
class ReviewCandidate:
    identity: ReviewIdentity
    event: dict
    obligation: str | None
    issue: str | None = None
    before_native_binding: bool = False

    @property
    def payload(self):
        return self.event["payload"]

    def describe(self):
        identity = self.identity
        return (f"{identity.task} R{identity.round} reviewer {identity.reviewer!r}, "
                f"transaction {self.event.get('transaction_id')} event {self.event.get('event_id')} "
                f"seq {self.event.get('seq')}, requested {identity.filename}")


@dataclass(frozen=True)
class EvidenceRow:
    path: str
    line: int
    text: str

    @property
    def location(self):
        return f"{self.path}:{self.line}"


@dataclass(frozen=True)
class ReviewFile:
    path: Path
    data: bytes
    text: str
    fields: dict
    verdict: str
    date: str

    def field(self, name, *, required=True):
        values = self.fields.get(name, ())
        if len(values) == 1:
            return values[0]
        if not values and not required:
            return None
        raise ValueError(f"{self.path.name}: missing or ambiguous {name}")


@dataclass(frozen=True)
class ResolvedReview:
    candidate: ReviewCandidate
    file: ReviewFile
    row: EvidenceRow
    history: tuple = ()


def read_original(root, path):
    relative = (root / str(path).replace("\\", "/")).relative_to(root).as_posix()
    safe = _project_path(root, relative)
    _regular_stat(safe)
    return relative, safe.read_bytes()


def _read_machine_file(root, path):
    from checks.review_domain import _normalize_review_conclusion

    _, data = read_original(root, path)
    text = data.decode("utf-8-sig")
    fields = defaultdict(list)
    verdicts = []
    for line in text.splitlines():
        if match := _FIELD.fullmatch(line):
            fields[match[1]].append(match[2])
        elif match := _VERDICT.fullmatch(line.rstrip()):
            verdicts.append(_normalize_review_conclusion(match[1]))
    if len(verdicts) != 1 or not verdicts[0]:
        raise ValueError(f"{path.name}: missing or ambiguous machine verdict")
    dates = fields.get("date", ())
    if len(dates) != 1 or date.fromisoformat(dates[0]).isoformat() != dates[0]:
        raise ValueError(f"{path.name}: missing or ambiguous date")
    return ReviewFile(path, data, text, dict(fields), verdicts[0], dates[0])


def _verify_machine(candidate, record):
    from checks.review_domain import _normalize_review_conclusion
    from review_record import _MODE_FIELD_RE

    entry = candidate.payload
    identity = candidate.identity
    expected = {
        "task": identity.task, "round": f"R{identity.round}", "reviewer": identity.reviewer,
        "report": entry.get("report_path"), "report_sha256": entry.get("report_sha256"),
        "snapshot_commit": entry.get("commit"), "snapshot_worktree": entry.get("worktree"),
        "scope": entry.get("scope"), "snapshot_tree": entry.get("tree"),
    }
    for key, value in expected.items():
        if record.field(key, required=value is not None) != value:
            raise ValueError(f"{record.path.name}: {key} conflicts with its ledger event")
    if (record.verdict != _normalize_review_conclusion(entry.get("verdict", ""))
            or not _SHA256.fullmatch(entry.get("report_sha256") or "")):
        raise ValueError(f"{record.path.name}: verdict or report SHA-256 conflicts with its ledger event")
    observed = record.field("observed_loop", required=False)
    if (json.loads(observed) if observed is not None else None) != entry.get("observed_loop"):
        raise ValueError(f"{record.path.name}: observed unit scope differs from the ledger")
    binding = entry.get("loop_binding")
    if binding is not None and (not isinstance(binding, dict) or not {"unit", "gate", "iteration", "attempt"} <= binding.keys()):
        raise ValueError(f"{record.path.name}: malformed ledger gate binding")
    binding = binding or {}
    for key in {"unit", "gate", "iteration", "attempt", "release_version", "release_reviewer", "outcome_check"} | binding.keys():
        value = binding.get(key)
        stored = record.field(key, required=value is not None)
        if isinstance(value, (dict, list)):
            try:
                stored = ast.literal_eval(stored)
            except (SyntaxError, ValueError) as exc:
                raise ValueError(f"{record.path.name}: malformed {key} binding") from exc
        elif value is not None:
            value = str(value)
        if stored != value:
            raise ValueError(f"{record.path.name}: {key} gate binding differs from the ledger")
    bindings = entry.get("bindings")
    if bindings is not None:
        pins = re.findall(r"^- snapshot_bind: (.+)=([^=\s]+)\s*$", record.text, re.MULTILINE)
        modes = _MODE_FIELD_RE.findall(record.text)
        if len(dict(pins)) != len(pins) or dict(pins) != {b["path"]: b["hash"] for b in bindings}:
            raise ValueError(f"{record.path.name}: record file bindings differ from the ledger")
        if len(dict(modes)) != len(modes) or dict(modes) != {b["path"]: b["mode"] for b in bindings if b.get("mode")}:
            raise ValueError(f"{record.path.name}: record file modes differ from the ledger")


def _evidence_generation(root):
    """Identify the hot file and each published volume across atomic replacements."""
    hot = ".governance/evidence-log.md"
    archive = ".governance/archive/evidence"
    try:
        cold = evidence_archive_files(_project_path(root, archive))
    except FileNotFoundError:
        cold = ()
    generation = {}
    for relative in (hot, *(f"{archive}/{p.name}" for p in cold)):
        try:
            info = _regular_stat(_project_path(root, relative))
        except FileNotFoundError:
            if relative == hot:
                continue
            raise
        generation[relative] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return generation


def _read_evidence_rows(root, sources):
    rows = defaultdict(list)
    for relative in sources:
        _, data = read_original(root, relative)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            if relative.startswith(".governance/archive/evidence/"):
                raise UnicodeError(f"{relative}: {exc}") from exc
            raise
        for number, line in enumerate(text.splitlines(), 1):
            fields = line.strip().split("|", 2)
            if len(fields) == 3 and not fields[0] and fields[1].strip().startswith("REVIEW-"):
                rows[fields[1].strip()].append(EvidenceRow(relative, number, line.strip()))
    return rows


def _candidate_rows(root):
    before = _evidence_generation(root)
    for _ in range(2):
        try:
            rows = _read_evidence_rows(root, before)
        except (OSError, ValueError):
            after = _evidence_generation(root)
            if before == after:
                raise
        else:
            after = _evidence_generation(root)
            if before == after:
                return rows
        changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        before = after
    raise ValueError("review evidence sources changed during both reads: " + ", ".join(changed))


def _obligation_for(event, open_keys, registered):
    from review_record import RECORD_ONLY_LINE_KIND, recheck_obligation_key
    entry = event["payload"]
    if entry.get("verdict") != "NEEDS_CHANGE":
        return None
    binding = entry.get("loop_binding") or {}
    scope = f"{binding.get('unit')}-{binding.get('gate')}" if binding else None
    slug = (entry.get("line_reviewer_slug")
            if entry.get("line_kind") == RECORD_ONLY_LINE_KIND else None)
    key = recheck_obligation_key(
        entry["task_id"], entry["round"] + 1, scope=scope,
        line_reviewer_slug=(slug if isinstance(slug, str) and slug.strip()
                            else None))
    prior = open_keys.get(key)
    if prior is not None and prior.get("task_id") == entry["task_id"] and prior.get("gate_scope") == scope:
        return key
    for item in registered.get(event.get("transaction_id"), ()):
        if (obligation_key(item) == key and item.get("task_id") == entry["task_id"]
                and item.get("gate_scope") == scope and item.get("round") == entry["round"] + 1
                and item.get("created_by") == entry["review_id"] and item.get("prev_report") == entry.get("report_path")
                and item.get("prev_report_sha256") == entry.get("report_sha256")
                and item.get("commit") == entry.get("commit")):
            return key
    # Pre-binding ledger events already recognized by formal review readers
    # did not necessarily have an explicit registration in the same batch.
    if "bindings" not in entry:
        return None
    raise ValueError(f"{entry['review_id']}: cannot verify the original recheck obligation")


def _by_printed_id(events):
    from review_record import _record_names, _reviewer_slug

    registered = defaultdict(list)
    for event in events:
        if event.get("kind") == "recheck_obligation_registered":
            registered[event.get("transaction_id")].append(event["payload"])
    open_keys = {}
    native_seen = False
    by_id = defaultdict(list)
    for event in events:
        entry = event.get("payload") or {}
        kind = event.get("kind")
        if kind == "recheck_obligation_registered":
            open_keys[obligation_key(entry)] = entry
        elif kind == "recheck_obligation_cleared":
            open_keys.pop(obligation_key(entry), None)
        elif kind == "review_recorded" and event.get("actor") == "review_record":
            if "loop_binding" in entry or "observed_loop" in entry:
                native_seen = True
            ref, task, round_n, reviewer = (entry.get(k) for k in ("review_id", "task_id", "round", "reviewer"))
            if (not (isinstance(ref, str) and isinstance(task, str) and _TASK.fullmatch(task)
                     and type(round_n) is int and round_n >= 0 and isinstance(reviewer, str))):
                continue
            names = [_record_names(task, round_n)]
            if slug := _reviewer_slug(reviewer):
                names.append(_record_names(task, round_n, slug))
            for name, review_id in names:
                if ref == review_id:
                    identity = ReviewIdentity(task, round_n, reviewer, name)
                    try:
                        obligation = _obligation_for(event, open_keys, registered)
                        candidate = ReviewCandidate(identity, event, obligation, before_native_binding=not native_seen)
                    except (KeyError, TypeError, ValueError) as exc:
                        candidate = ReviewCandidate(identity, event, None, str(exc))
                    by_id[ref].append(candidate)
    return dict(by_id)


def _pre_native_file_binding(candidate, record_date):
    """Recognize the original file-binding event and its recorded generation."""
    entry = candidate.payload
    if (not candidate.before_native_binding or not _legacy_file_binding_payload(entry)
            or not entry["bindings"]):
        return False
    try:
        stamp = datetime.fromisoformat(candidate.event["timestamp"])
        if stamp.tzinfo is None:
            return False
        stamp = stamp.astimezone(timezone.utc)
        recorded_day = date.fromisoformat(record_date)
    except (KeyError, ValueError, TypeError, OverflowError):
        return False
    # The transaction clock is UTC and the writer used local date.today().
    return stamp < _NATIVE_GATE_INTRODUCED and abs((recorded_day - stamp.date()).days) <= 1


def _matching_rows(ref, candidate, verdict, record_date, rows, *, allow_identical=False):
    from review_record import _evidence_pins, _evidence_row, review_native_gate

    if candidate.issue:
        raise ValueError(f"{ref}: {candidate.issue} ({candidate.describe()})")
    identity = candidate.identity
    entry = candidate.payload
    commit = entry["commit"] if _OID.fullmatch(entry.get("commit") or "") else None
    pins = _evidence_pins(entry["report_sha256"], commit, [candidate.obligation] if candidate.obligation else ())
    gate = review_native_gate(entry)
    def render(display_gate):
        row, _ = _evidence_row(
            identity.task, identity.round, verdict, identity.reviewer, entry["report_path"],
            identity.filename, record_date, review_id=ref, pins=pins, gate_id=display_gate)
        return row.strip()

    # Some pre-file-binding transactions have a genuine legacy gate label
    # in the official row but no native runtime binding in the ledger.
    def expected(row):
        if "bindings" not in entry and gate is None:
            cells = row.text.split("|")
            label = cells[9].strip() if len(cells) > 10 else ""
            historical_gate = label if re.fullmatch(r"G[0-9]+", label) else None
        elif gate is None and _pre_native_file_binding(candidate, record_date):
            # The previous writer emitted a fixed display label, never a
            # native binding. Preserve ordinary unbound (dash) rows as well.
            fields = row.text.split("|")
            historical_gate = "G11" if len(fields) > 10 and fields[9].strip() == "G11" else None
        else:
            historical_gate = gate
        return render(historical_gate)

    exact = [row for row in rows if row.text == expected(row)]
    if len(exact) != 1 and not (allow_identical and len({row.text for row in exact}) == 1):
        # Both the pre-native writer and a current record-only review can
        # leave this same file-binding payload without identifying the writer.
        if (len(rows) == 1 and _legacy_file_binding_payload(entry)
                and rows[0].text == render("G11")):
            raise ValueError(
                f"{ref}: evidence row at {rows[0].location} differs only in gate column 9 (G11). "
                f"The transaction has no native gate binding ({candidate.describe()}). "
                "These records do not identify which writer produced the label. Preserve the originals "
                "and verify the writer version against the original run evidence. For a current gate, "
                "register a separate review-record receipt with the actual --unit and --gate.")
        report = ", ".join(row.location for row in rows) or "no hot or cold occurrence"
        issue = "multiple physical matches" if exact else "missing or conflicting identity, artifacts or state"
        raise ValueError(f"{ref}: evidence row {issue} ({report}) for {candidate.describe()}")
    return exact


def _resolve_chain_rows(ref, verified, sources):
    """Account for one physical row per verified transaction, including repeats."""
    repeated = len(verified) > 1
    groups = defaultdict(list)
    for index, (candidate, record) in enumerate(verified):
        matches = _matching_rows(ref, candidate, record.verdict, record.date, sources,
                                 allow_identical=repeated)
        groups[matches[0].text].append((index, matches))

    resolved = [None] * len(verified)
    used_rows = set()
    for group in groups.values():
        matches = group[0][1]
        if len(group) != len(matches):
            locations = ", ".join(row.location for row in matches)
            issue = "multiple" if len(matches) > len(group) else "missing"
            raise ValueError(f"{ref}: evidence row {issue} physical matches ({locations}) for "
                             f"{len(group)} verified transactions and {len(matches)} rows")
        # Identical historical projections carry no transaction identifier.
        # The full verified force chain accounts for the exact multiplicity;
        # pairing equivalent bytes in scan order gives each transaction a
        # different physical row without interpreting file order as authority.
        for (index, _), row in zip(group, matches):
            candidate, record = verified[index]
            resolved[index] = ResolvedReview(candidate, record, row)
            used_rows.add(row)
    if repeated:
        identity = verified[-1][0].identity
        for row in sources:
            fields = row.text.split("|")
            if (row not in used_rows and len(fields) > 7 and fields[2].strip() == identity.task
                    and fields[7].strip() == (identity.reviewer or "unknown")):
                raise ValueError(f"{ref}: evidence row {row.location} has no verified force transaction")
    return resolved


def _verify_force_transactions(ref, chain):
    """A same-identity replacement requires distinct, independent transactions."""
    if len(chain) < 2:
        return
    for key in ("transaction_id", "event_id"):
        values = [candidate.event.get(key) for candidate in chain]
        if any(not isinstance(value, str) or not value for value in values) or len(set(values)) != len(chain):
            raise ValueError(f"{ref}: force chain requires a distinct {key} for each replacement")
    # Before the writer protected an existing gate record from replacement,
    # a record-only force could leave a bound first transaction in history.
    if any(candidate.payload.get("loop_binding") for candidate in chain[1:]):
        raise ValueError(f"{ref}: a replacement in a force chain cannot bind a gate")


class MissingReviewFile(ValueError):
    """No current file at the ledger-derived canonical path."""


class ReviewIdentities:
    """One read view which retains all raw candidates, independent of task filters."""

    def __init__(self, root, events):
        self.root = root
        self.by_id = _by_printed_id(events)
        self.rows = _candidate_rows(root)

    def for_task(self, task):
        return {ref: tuple(c for c in values if c.identity.task == task)
                for ref, values in self.by_id.items()
                if any(c.identity.task == task for c in values)}

    def resolve(self, ref, *, task=None, actual_names=None):
        candidates = self.by_id.get(ref, ())
        requested = {c.identity for c in candidates if task is None or c.identity.task == task}
        if not requested:
            raise ValueError(f"{ref}: no formal record for task {task}")
        if len(requested) != 1:
            raise ValueError(f"{ref}: ambiguous formal identities: " + "; ".join(c.describe() for c in candidates))
        identity, = requested
        gov = _project_path(self.root, ".governance")
        physical = {}
        for candidate in candidates:
            owner = candidate.identity
            if owner not in physical:
                try:
                    physical[owner] = _regular_stat(_project_path(self.root, f".governance/{owner.filename}"))
                except FileNotFoundError:
                    continue
        chosen = physical.get(identity)
        sources = self.rows.get(ref, ())
        if chosen is None:
            details = "; ".join(c.describe() for c in candidates if c.identity == identity)
            raise MissingReviewFile(f"{ref}: formal machine file is missing: {details}; evidence rows {[r.location for r in sources]}")
        collision = [other for other, stat in physical.items()
                     if identity != other and os.path.samestat(chosen, stat)]
        filenames = {owner.filename for owner in physical}
        actual_names = sorted(filenames.intersection(actual_names if actual_names is not None else (p.name for p in gov.iterdir())))
        if collision:
            details = "; ".join(c.describe() for c in candidates if c.identity in collision or c.identity == identity)
            raise ValueError(f"{ref}: conflicting physical machine file: {details}; actual entries {actual_names}; "
                             f"evidence rows {[r.location for r in sources]}")
        if identity.filename not in actual_names:
            raise ValueError(f"{ref}: expected actual machine filename {identity.filename}; found {actual_names}")
        chain = [c for c in candidates if c.identity == identity]
        return self._current(ref, gov, chain, sources)

    def _current(self, ref, gov, chain, sources):
        identity = chain[-1].identity
        path = gov / identity.filename
        verified = []
        used_files = set()
        _verify_force_transactions(ref, chain)
        for candidate in reversed(chain):
            if path in used_files:
                raise ValueError(f"{ref}: cyclic force evidence")
            used_files.add(path)
            try:
                record = _read_machine_file(self.root, path)
                _verify_machine(candidate, record)
            except (OSError, KeyError, TypeError, UnicodeError, ValueError) as exc:
                raise ValueError(f"{ref}: cannot verify {candidate.describe()}: {exc}") from exc
            verified.append((candidate, record))
            force = record.field("force_overwrite", required=False)
            if len(used_files) == len(chain):
                if force is not None:
                    raise ValueError(f"{ref}: force evidence has no corresponding preceding transaction")
                break
            if not force:
                raise ValueError(f"{ref}: multiple committed transactions for the same identity without a force chain: "
                                 + "; ".join(c.describe() for c in chain))
            match = _BACKUP.fullmatch(force)
            if not match or not re.fullmatch(re.escape(Path(identity.filename).stem) + r"\.pre-\d{8}T\d{12}\.md", match[1]):
                raise ValueError(f"{ref}: invalid force backup name for {identity.filename}")
            path = gov / match[1]
        *history, current = _resolve_chain_rows(ref, list(reversed(verified)), sources)
        return ResolvedReview(current.candidate, current.file, current.row, tuple(history))


def is_review_backup(name):
    """Only the timestamped sibling produced by the record-only force writer."""
    return re.fullmatch(r"review-[A-Za-z0-9][\w.-]*-R[0-9]+(?:-[a-z0-9-]+)?\.pre-[0-9]{8}T[0-9]{12}\.md", name, re.ASCII) is not None


class AggregateReviews:
    """One aggregate scan. Replace the physical faces of each formal identity with its verified current record."""

    def __init__(self, governance_dir):
        from authority_ledger import _read_events_raw, ledger_paths
        self.current = []
        self.ids = set()
        self.filenames = set()
        self.issues = []
        self.live = governance_dir.name == ".governance"
        if not self.live:
            return
        root = governance_dir.parent
        _, ledger_path, _ = ledger_paths(governance_dir)
        try:
            try:
                ledger_path = _project_path(root, ledger_path.relative_to(root).as_posix())
            except FileNotFoundError:
                return
            _regular_stat(ledger_path)
            events, integrity = _read_events_raw(ledger_path)
            if not integrity["ok"]:
                raise ValueError("review ledger integrity check failed: " + "; ".join(integrity["problems"]))
            if not any(event["kind"] == "review_recorded" and event.get("actor") == "review_record" for event in events):
                return
            identities = ReviewIdentities(root, events)
            actual_names = {p.name for p in governance_dir.iterdir()}
            for ref, candidates in identities.by_id.items():
                self.ids.add(ref)
                self.filenames.update(c.identity.filename.casefold() for c in candidates)
                for task in sorted({c.identity.task for c in candidates}):
                    try:
                        self.current.append(identities.resolve(ref, task=task, actual_names=actual_names))
                    except MissingReviewFile as exc:
                        archived = self._sole_archived_row(ref, candidates, identities.rows.get(ref, ()))
                        self.issue(ref, task, str(exc), archived=archived)
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        self.issue(ref, task, str(exc))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.issue(ledger_path.name, "", str(exc))

    @staticmethod
    def _sole_archived_row(ref, candidates, rows):
        # This verifies a surviving historical row for a notice. It cannot
        # replace the file or authorize a verdict, even for a completed task.
        if len(candidates) != 1 or len(rows) != 1 or not rows[0].path.startswith(".governance/archive/evidence/"):
            return None
        candidate = candidates[0]
        fields = rows[0].text.split("|")
        try:
            day = date.fromisoformat(fields[8].strip()).isoformat()
            row, = _matching_rows(ref, candidate, candidate.payload["verdict"], day, rows)
            return row.location
        except (IndexError, KeyError, TypeError, ValueError):
            return None

    def issue(self, source, task, reason, *, archived=None):
        diagnostic = {"source": source, "task_ids": task, "reason": reason}
        if archived is not None:
            diagnostic["archived_row"] = archived
        if diagnostic not in self.issues:
            self.issues.append(diagnostic)

    def legacy_row(self, line):
        parts = line.strip().split("|")
        if len(parts) < 7:
            return True
        ref = parts[1].strip()
        if ref in self.ids:
            return False
        if (self.live and ref.startswith("REVIEW-") and "review-record CLI 机器写入" in parts[4]
                and re.search(r"; report_sha256=[0-9a-f]{12}(?:;|$)", parts[6].strip())):
            self.issue(ref, parts[2].strip(), f"{ref}: pinned review row has no verified ledger identity")
            return False
        return True

    def legacy_file(self, name, text=""):
        if name.casefold() in self.filenames or is_review_backup(name):
            return False
        if (self.live and text.startswith("# Review Record (machine-written by review-record)")
                and re.search(r"(?m)^- report_sha256: [0-9a-f]{64}\s*$", text)):
            task = re.search(r"(?m)^- task: (.+)$", text)
            self.issue(name, task[1].strip() if task else "", f"{name}: pinned machine file has no verified ledger identity")
            return False
        return True
