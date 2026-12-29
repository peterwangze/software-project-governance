"""Read-only verification of the evidence consumed by native work units."""

import hashlib
import json
import re
from contextvars import ContextVar
from pathlib import Path

from governance_readers import read_health_snapshot
from loop_workflow import _payload, _review_receipt, runtime_path


_RECEIPT_CONTEXT = ContextVar("receipt_purpose_context", default=None)


class _ReceiptContext:
    """One historical verification context and its per-context disclosures."""

    def __init__(self, purpose):
        self.purpose = purpose
        self.disclosures = []
        self._seen = set()

    def add(self, item):
        key = (item.get("unit"), item.get("review"), item.get("tree"))
        if key not in self._seen:
            self._seen.add(key)
            self.disclosures.append(item)


class _ReceiptPurpose:
    def __init__(self, purpose):
        self.purpose = "history" if purpose == "history" else "authorize"
        self._token = None
        self._context = None

    def __enter__(self):
        current = _RECEIPT_CONTEXT.get()
        if self.purpose == "history" and current is not None and current.purpose == "history":
            context = current
        else:
            context = _ReceiptContext(self.purpose)
        self._token = _RECEIPT_CONTEXT.set(context)
        self._context = context
        return context

    def __exit__(self, *exc_info):
        _RECEIPT_CONTEXT.reset(self._token)
        return False


def receipt_purpose(purpose="history"):
    """FIX-715 read-only verification context (``history`` or strict)."""
    return _ReceiptPurpose(purpose)


def resolve_receipt_purpose(purpose=None):
    """Explicit purpose wins; otherwise the active context; else authorize."""
    if purpose is not None:
        return "history" if purpose == "history" else "authorize"
    context = _RECEIPT_CONTEXT.get()
    return context.purpose if context is not None else "authorize"


def current_receipt_context():
    return _RECEIPT_CONTEXT.get()


def merge_receipt_disclosures(items, target=None):
    """Merge accepted disclosure items into the context and an optional list."""
    if not items:
        return
    context = _RECEIPT_CONTEXT.get()
    if context is not None:
        for item in items:
            context.add(item)
    if target is not None:
        seen = {(entry.get("unit"), entry.get("review"), entry.get("tree"))
                for entry in target if isinstance(entry, dict)}
        for item in items:
            key = (item.get("unit"), item.get("review"), item.get("tree"))
            if key not in seen:
                seen.add(key)
                target.append(item)


def command_observation_passes(observation):
    """Compare the complete decoded stdout, tolerating only the terminal line ending."""
    actual, expected = observation.get("stdout"), observation.get("expected_output")
    if (type(observation.get("returncode")) is not int or observation["returncode"] != 0
            or "error" in observation or not isinstance(actual, str) or not isinstance(expected, str)):
        return False
    return actual.replace("\r\n", "\n").removesuffix("\n") == expected.replace("\r\n", "\n").removesuffix("\n")


def _observation_result(root, unit, history, attempt):
    from delivery_acceptance import _project_path

    ref = history["evidence_ref"]
    match = re.fullmatch(r"loop-evidence/([0-9a-f]{64})\.json", ref)
    if not match:
        raise ValueError("unexpected observation reference")
    path = _project_path(root, ".governance/" + ref)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != match.group(1):
        raise ValueError("observation bytes changed")
    data = json.loads(raw)
    if (data["unit"], data["gate"], data["iteration"], data["attempt"]) != (
        unit["flow_unit_id"], history["gate"], history["iteration"], attempt
    ):
        raise ValueError("observation belongs to another unit, gate or attempt")
    if history["actor"] == "delivery-acceptance":
        if (data.get("contract_sha256") != (unit.get("product_contract_sha256") or unit.get("delivery_contract_sha256"))
                or data.get("receipt_verdict") not in {"PASS", "FAIL"}
                or not re.fullmatch("[0-9a-f]{64}", data.get("receipt_sha256", ""))):
            raise ValueError("product acceptance disagrees with the frozen contract")
        return "APPROVED" if data["receipt_verdict"] == "PASS" else "NEEDS_CHANGE"
    if (history["actor"] != "acceptance-command" or data.get("command") != unit.get("acceptance_command")
            or data.get("expected_output") != unit.get("expected_output")):
        raise ValueError("observation disagrees with the declared acceptance operation")
    return "APPROVED" if command_observation_passes(data) else "NEEDS_CHANGE"


def review_id_from_ref(ref):
    if not isinstance(ref, str):
        return None
    match = re.fullmatch(r"review-(.+-R\d+)(-[a-z0-9-]+)?\.md", ref)
    return "REVIEW-" + match[1] + (match[2] or "").upper() if match else None


def _load_review_ledger(root):
    from authority_ledger import LedgerWriter
    return LedgerWriter(Path(root) / ".governance")


def shared_review_ledger(root):
    """One loaded authority ledger shared inside a read-only pass.

    Standalone calls re-read the events file.  A verifier handed this loaded
    ledger reuses it for the same events path instead of reading it again.
    """
    return read_health_snapshot(_load_review_ledger, Path(root))


def checked_review_ledger(root):
    """Read the complete raw chain, including malformed or duplicated review facts."""
    return read_health_snapshot(_read_checked_review_ledger, Path(root))


def _read_checked_review_ledger(root):
    try:
        writer = shared_review_ledger(root)
        if not writer.integrity["ok"]:
            raise ValueError("; ".join(writer.integrity["problems"]))
        for event in writer.events:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                raise ValueError(f"invalid event payload at seq {event.get('seq')}")
            if event.get("kind") == "review_recorded" and not isinstance(payload.get("review_id"), str):
                raise ValueError(f"invalid review identity at seq {event.get('seq')}")
        return writer
    except (OSError, TypeError, AttributeError, KeyError, ValueError) as exc:
        raise ValueError(f"cannot verify the review ledger at {root}/.governance/authority-ledger: {exc}") from exc


def _build_ledger_review_index(ledger):
    """One read-only index over one loaded authority ledger."""
    from authority_ledger import _review_payload_issue, obligation_key

    events = ledger.events
    by_review = {}
    by_transaction = {}
    review_complete = transaction_complete = True
    for event in events:
        txn = event.get("transaction_id")
        try:
            by_transaction.setdefault(txn, []).append(event)
        except TypeError:
            transaction_complete = False
        if event.get("kind") == "review_recorded":
            payload = event.get("payload")
            if not isinstance(payload, dict):
                review_complete = False
                continue
            review_id = payload.get("review_id")
            try:
                by_review.setdefault(review_id, []).append(event)
            except TypeError:
                review_complete = False

    open_obligations = {}
    prior_open_obligations = [()]
    current = ()
    broken = False
    for event in events:
        if not broken:
            if _review_payload_issue(event) is not None:
                broken = True
            else:
                payload = event.get("payload") or {}
                kind = event.get("kind")
                changed = False
                if kind == "recheck_obligation_registered":
                    open_obligations[obligation_key(payload)] = dict(
                        payload, _seq=event.get("seq"))
                    changed = True
                elif kind == "recheck_obligation_cleared":
                    key = obligation_key(payload)
                    if key in open_obligations:
                        del open_obligations[key]
                        changed = True
                if changed:
                    current = tuple(sorted(
                        open_obligations.values(),
                        key=lambda item: item.get("_seq", 0)))
        prior_open_obligations.append(current)
    return {
        "by_review": by_review,
        "review_complete": review_complete,
        "by_transaction": by_transaction,
        "transaction_complete": transaction_complete,
        "prior_open_obligations": prior_open_obligations,
    }


def _build_ledger_review_index_cached(ledger, _count, _first, _last_seq,
                                      _last_hash):
    return _build_ledger_review_index(ledger)


def _ledger_review_index(ledger):
    """Share one ledger index inside a read-only pass; standalone calls rebuild."""
    events = getattr(ledger, "events", ())
    try:
        hash(ledger)
    except TypeError:
        return _build_ledger_review_index(ledger)
    first = events[0] if events else {}
    last = events[-1] if events else {}
    return read_health_snapshot(
        _build_ledger_review_index_cached, ledger, len(events),
        first.get("hash"), last.get("seq"), last.get("hash"))


def review_events(ledger, review_id):
    index = _ledger_review_index(ledger)
    if index["review_complete"]:
        try:
            return list(index["by_review"].get(review_id, ()))
        except TypeError:
            pass
    return [event for event in ledger.events if event.get("kind") == "review_recorded"
            and event["payload"].get("review_id") == review_id]


def _formal_rows(root):
    return read_health_snapshot(_read_formal_rows, Path(root))


def _read_formal_rows(root):
    from archive_indexing import evidence_archive_files, iter_evidence_family_rows
    from delivery_acceptance import _project_path, _regular_stat

    root = Path(root)
    hot = root / ".governance/evidence-log.md"
    def sources():
        governance = None
        try:
            governance = _project_path(root, ".governance")
        except FileNotFoundError:
            pass
        archives = []
        if governance is not None:
            try:
                archive_dir = _project_path(
                    root, ".governance/archive/evidence")
            except FileNotFoundError:
                archive_dir = None
            if archive_dir is not None:
                archives = evidence_archive_files(archive_dir)
        signature = {}
        if governance is not None:
            try:
                st = _regular_stat(governance / "evidence-log.md")
            except FileNotFoundError:
                pass
            else:
                signature[hot] = (
                    st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        for path in archives:
            try:
                st = _regular_stat(path)
            except FileNotFoundError:
                raise ValueError(
                    f"evidence archive moved during verification: {path}; retry")
            signature[path] = (
                st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        return archives, signature

    archives, before = sources()
    rows = {}
    for row in iter_evidence_family_rows(hot, archives, "| REVIEW-"):
        rows.setdefault(row["row_id"], []).append(row)
    if sources() != (archives, before):
        raise ValueError("the hot evidence ledger or an archive moved during verification; retry")
    return rows


def _awaiting_user_mode(record, text):
    marked = "awaiting_user" in record
    if marked and (record["awaiting_user"] is not True or record["verdict"] != "BLOCKED"):
        raise ValueError("invalid awaiting_user mode in the original review transaction")
    if text is not None:
        # Use the complete, unique verdict line required by loop_workflow._review_receipt.
        verdicts = list(re.finditer(r"^\*\*审查结论\*\*: \*\*[A-Z_]+\*\*$", text, re.MULTILINE))
        if len(verdicts) != 1:
            raise ValueError("expected one machine-recorded ledger review and verdict")
        lines = text[:verdicts[0].start()].splitlines()
        fields = [i for i, line in enumerate(lines) if re.match(
            r"^[ \t]*[-*+][ \t]*awaiting_user(?=[ \t:=：]|$)", line, re.IGNORECASE)]
        if fields:
            pos = fields[0]
            if (len(fields) != 1 or lines[pos] != "- awaiting_user: true" or pos == 0
                    or lines[pos - 1] != f"- scope: {record['scope']}"):
                raise ValueError("invalid awaiting_user field in the machine review receipt")
        if marked != bool(fields):
            raise ValueError("awaiting_user differs between the machine receipt and its original transaction")
    return marked


def _obligation_proof(ledger, event, *, awaiting_user):
    from authority_ledger import fold_state, obligation_key
    from review_record import _OBLIGATION_DISCHARGING_RESULTS

    record = event["payload"]
    task, rnd, rid = record["task_id"], record["round"], record["review_id"]
    binding = record["loop_binding"]
    scope = f"{binding['unit']}-{binding['gate']}"
    # The original transaction owned the decision; the current snapshot may already
    # contain a later, legitimate clearance.
    index = _ledger_review_index(ledger)
    seq = event["seq"]
    if (isinstance(seq, int) and 0 <= seq - 1
            < len(index["prior_open_obligations"])):
        prior = list(index["prior_open_obligations"][seq - 1])
    else:
        prior = fold_state(ledger.events[:seq - 1])["open_recheck_obligations"]
    expected = [("review_recorded", record)]
    existing = next((obligation_key(item) for item in prior if item.get("gate_scope") == scope), None)
    if not awaiting_user and existing and record["verdict"] in _OBLIGATION_DISCHARGING_RESULTS:
        expected.append(("recheck_obligation_cleared", {"obligation_id": existing, "task_id": task,
                         "round": rnd, "cleared_by": rid, "verdict": record["verdict"]}))
    obligation = None
    if record["verdict"] == "NEEDS_CHANGE":
        obligation = f"RECHECK-{scope}-R{rnd + 1}"
        if not any(obligation_key(item) == obligation for item in prior):
            expected.append(("recheck_obligation_registered", {"obligation_id": obligation,
                             "task_id": task, "round": rnd + 1, "created_by": rid, "gate_scope": scope,
                             "prev_report": record["report_path"], "prev_report_sha256": record["report_sha256"],
                             "commit": record["commit"]}))
    txn = event["transaction_id"]
    if isinstance(txn, str) and index["transaction_complete"]:
        batch = list(index["by_transaction"].get(txn, ()))
    else:
        batch = [e for e in ledger.events if e.get("transaction_id") == txn]
    if (not txn or not event.get("event_id") or any(e.get("actor") != "review_record" for e in batch)
            or [(e["kind"], e["payload"]) for e in batch] != expected
            or [e["seq"] for e in batch] != list(range(event["seq"], event["seq"] + len(expected)))):
        raise ValueError(f"review {rid}: incomplete or contradictory original transaction {txn}")
    return obligation


def formal_review(root, unit, gate, review_id, *, ledger=None, scan=None):
    """Authenticate the raw transaction and its one original hot or archived evidence row."""
    from review_record import _evidence_row, _reviewer_slug
    from governance_readers import governance_table_cells
    from delivery_acceptance import _project_path, _regular_stat
    from datetime import date

    root = Path(root)
    ledger = ledger if ledger is not None else checked_review_ledger(root)
    if not ledger.integrity["ok"]:
        raise ValueError(f"{review_id}: incomplete authority ledger; restore the original chain")
    events = review_events(ledger, review_id)
    txns = [e.get("transaction_id") for e in events]
    canonical = "review-" + review_id.removeprefix("REVIEW-") + ".md"
    where = f"{review_id}, unit {unit['flow_unit_id']}, gate {gate}, attempt {len(unit.get('gate_history', []))}, CAS {unit['loop_state'].get('cas_version')}, transaction(s) {txns}"
    search = ".governance/evidence-log.md and .governance/archive/evidence/"
    if len(events) != 1 or events[0].get("actor") != "review_record":
        raise ValueError(f"{where}: expected one original review_record transaction for {canonical}; search {search}")
    event = events[0]
    record = event["payload"]
    if (not isinstance(record, dict) or any(not isinstance(record.get(key), str) or not record[key]
            for key in ("task_id", "reviewer", "verdict", "report_path", "report_sha256", "commit", "worktree", "scope"))
            or type(record.get("round")) is not int or not isinstance(record.get("bindings"), list)
            or any(not isinstance(pin, dict) or not isinstance(pin.get("path"), str)
                   or not isinstance(pin.get("hash"), str) for pin in record["bindings"])):
        raise ValueError(f"{where}: invalid review identity or fields in the original ledger registration")
    stem = f"{record['task_id']}-R{record['round']}"
    suffix = _reviewer_slug(str(record.get("reviewer") or ""))
    names = {"REVIEW-" + stem: "review-" + stem + ".md"}
    if suffix:
        names["REVIEW-" + stem + "-" + suffix.upper()] = "review-" + stem + "-" + suffix + ".md"
    name = names.get(review_id)
    if not isinstance(record.get("loop_binding"), dict):
        raise ValueError("review scope, evidence or verdict disagrees with its ledger transaction")
    if not name or record["task_id"] != unit["task_id"]:
        raise ValueError(f"{where}: review identity, task or scope disagrees with its ledger transaction")
    problems = []
    text = None
    try:
        path = _project_path(root, ".governance/" + name)
        _regular_stat(path)
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        problems.append(f"machine receipt {name}: {exc}")
    try:
        if scan is not None:
            if scan.formal_rows is None:
                scan.formal_rows = _formal_rows(root)
            rows = scan.formal_rows.get(review_id, [])
        else:
            rows = _formal_rows(root).get(review_id, [])
        if len(rows) != 1:
            raise ValueError(f"expected one formal evidence row, found {len(rows)}: {[r['file'] for r in rows]}")
        awaiting_user = _awaiting_user_mode(record, text)
        obligation = _obligation_proof(ledger, event, awaiting_user=awaiting_user)
        if text is not None:
            dates = re.findall(r"^- date: ([^\r\n]+)$", text, re.MULTILINE)
            if len(dates) != 1 or date.fromisoformat(dates[0]).isoformat() != dates[0]:
                raise ValueError("invalid machine receipt date")
            pins = f"report_sha256={record['report_sha256'][:12]}; commit={record['commit'][:12] if not record['commit'].startswith('git:') else 'none'}"
            if obligation:
                pins += "; obligation=" + obligation
            expected, _ = _evidence_row(
                record["task_id"], record["round"], record["verdict"], record["reviewer"],
                record["report_path"], name, dates[0], review_id=review_id, pins=pins,
                gate_id=record["loop_binding"]["gate"])
            # A legitimate path may contain an unmatched '[' or a pipe. Protect the
            # exact writer-emitted artifact cell before the generic Markdown splitter.
            artifact = f" | {record['report_path']}; {name}; {pins} | "
            actual = rows[0]["line"]
            if (actual.count(artifact) != 1 or governance_table_cells(actual.replace(artifact, " | ARTIFACT | "))
                    != governance_table_cells(expected.replace(artifact, " | ARTIFACT | "))):
                raise ValueError(f"formal evidence row disagrees with original transaction in {rows[0]['file']}")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        problems.append(f"formal evidence ({search}): {exc}")
    if problems:
        raise ValueError(f"{where}: {'; '.join(problems)}. Preserve the original transaction and restore its verified originals before consuming {review_id}")
    return name, text, record


class PublishedReceiptScan:
    """Confirm the immutable Git pins used by this scan after a review passes its ledger checks."""

    def __init__(self, evidence_refs):
        self.evidence_refs = evidence_refs
        self._loaded = False
        self.objects = None
        self.formal_rows = None

    def objects_for(self, root, ledger):
        if not self._loaded:
            from review_record import PublishedReviewObjects
            selected = (None if self.evidence_refs is None else
                        {review_id_from_ref(ref) for ref in self.evidence_refs})
            self._loaded = True
            self.evidence_refs = None
            try:
                self.objects = PublishedReviewObjects(root, (
                    row for row in ledger.state["reviews"] if isinstance(row, dict)
                    and isinstance(row.get("review_id"), str)
                    and (selected is None or row["review_id"] in selected)))
            except (OSError, RuntimeError):
                # Resolving the Git root may fail. The individual reader still judges the receipt.
                pass
        return self.objects


def _new_health_receipt_scan(root):
    return PublishedReceiptScan(None)


def health_receipt_scan(root, fallback):
    """Combine batch Git object checks in a health pass and retain explicit scans elsewhere."""
    return read_health_snapshot(_new_health_receipt_scan, Path(root), inactive=fallback)


def verify_attempt(root, unit, item, attempt, *, ledger=None, review_objects=None, published_scan=None,
                   purpose=None, disclosures=None):
    """Verify the frozen receipt bound to this gate, unit and attempt."""
    effective_purpose = resolve_receipt_purpose(purpose)
    ref = item["evidence_ref"]
    binding = None
    pending = []
    if ref.startswith("review-"):
        review_id = review_id_from_ref(ref)
        if not review_id:
            raise ValueError("invalid review receipt name")
        name, binding, receipt = _review_receipt(root, unit, item["gate"], review_id,
                                                published=True, ledger=ledger, review_objects=review_objects,
                                                published_scan=published_scan, purpose=effective_purpose,
                                                disclosures=pending)
        if name != ref or (binding.get("iteration"), binding.get("attempt")) != (item["iteration"], attempt):
            raise ValueError("review belongs to another attempt")
        result = receipt["verdict"]
    else:
        result = _observation_result(root, unit, item, attempt)
    if result != item["result"]:
        raise ValueError("gate result differs from its evidence")
    merge_receipt_disclosures(pending, disclosures)
    return binding


def receipt_issues(root, disclosures=None):
    """Check each receipt in its own historical attempt, without executing host operations."""
    try:
        units = _payload(runtime_path(root))["flow_units"]
    except (OSError, UnicodeError, ValueError) as exc:
        return [str(exc)]
    from authority_ledger import LedgerWriter

    issues = []
    ledger = None
    published_scan = PublishedReceiptScan(
        item["evidence_ref"] for unit in units for item in unit.get("gate_history", []))
    with receipt_purpose("history") as context:
        for unit in units:
            history = unit.get("gate_history", [])
            if unit["runtime_status"] == "completed" and (not history or history[-1]["decision"] != "exit"):
                issues.append(f"{unit['flow_unit_id']}: missing completion receipt")
            for attempt, item in enumerate(history):
                try:
                    if ledger is None and str(item.get("evidence_ref")).startswith("review-"):
                        ledger = LedgerWriter(runtime_path(root).parent)
                    verify_attempt(root, unit, item, attempt, ledger=ledger,
                                   published_scan=published_scan, disclosures=disclosures)
                except (AttributeError, KeyError, TypeError, OSError, UnicodeError, ValueError) as exc:
                    issues.append(f"{unit['flow_unit_id']} {item.get('gate')} #{attempt}: {exc}")
    if disclosures is not None:
        merge_receipt_disclosures(context.disclosures, disclosures)
    return issues


def require_task_exit(root, task):
    """Require a verified exit and account for every started unit owned by the task."""
    from loop_revalidation import exit_issue, owner_for
    from loop_workflow import _unfinished

    with receipt_purpose("history"):
        path = runtime_path(root)
        state = _payload(path)
        units = [unit for unit in state["flow_units"] if unit["task_id"] == task]
        if not units:
            raise ValueError(f"{task}: no registered work unit owns this ticket; "
                             f"use loop start --unit {task} --tier inner --goal <goal> --acceptance <criterion> "
                             "to register its goal and acceptance")
        if not any(unit["runtime_status"] == "completed" for unit in units):
            raise ValueError(f"{task}: no work unit has a certified exit")
        for unit in units:
            history = unit.get("gate_history", [])
            if unit["runtime_status"] == "dormant" and not history:
                # Unmet admission dependencies can keep an unused unit dormant.
                # Its children still have to be accounted for before closing the ticket.
                unit = {**unit, "dependencies": []}
            else:
                if unit["runtime_status"] != "completed" or not history or history[-1]["decision"] != "exit":
                    raise ValueError(f"{task}: work unit {unit['flow_unit_id']} has no certified exit")
                verify_attempt(root, unit, history[-1], len(history) - 1)
                if issue := exit_issue(root, unit, owner_for(state, unit)):
                    raise ValueError(f"{task}: {issue}")
            if waiting := _unfinished(root, state, unit, children=True):
                raise ValueError(f"{task}: unresolved work units {', '.join(waiting)}")
