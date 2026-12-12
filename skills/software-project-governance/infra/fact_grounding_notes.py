"""DEC-563 frozen-allowlist fact-grounding notes (read-only helper).

The commit-msg Step 12 fact-grounding scan greps recorded evidence rows for
speculation wording.  DEC-563 allows one historical row (EVD-2788) to be
exempted by a separately appended annotation row.  This helper is the only
judge of that exemption:

* the allowlist is frozen below (no CLI override, no wildcard/range/list);
* the target row is pinned by line number and SHA-256 of its normalized
  bytes (trailing CR/LF normalized to a single LF before hashing);
* the annotation row must be an ordinary EVD row whose title is
  ``事实依据检查豁免`` and whose body is
  ``豁免目标=EVD-2788；依据=DEC-563；理由=<...>``;
* the annotation author must be 用户 or an independent review role and must
  differ from the target row author (the Coordinator cannot self-certify);
* duplicate valid annotations invalidate every note for that target.

Stdout carries only valid exemptions as ``target<TAB>annotation<TAB>decision``.
Every invalid/duplicate case is reported on stderr (``invalid fact-note`` /
``duplicate fact-note for <id>``) and emits no exemption, so the caller keeps
its original block.  Unreadable ledgers and bad arguments exit non-zero
(fail-closed).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from datetime import date
from pathlib import Path

#: DEC-563 frozen allowlist — the ONLY rows this helper may exempt.
#: ``line_no``/``line_sha256`` are verified at runtime (the ledger is
#: append-only, so the line number is stable); ``snapshot_sha256`` records
#: the full-file snapshot taken when B1 started and is provenance only.
FROZEN_FACT_NOTES = {
    "EVD-2788": {
        "task": "FIX-665",
        "ledger": ".governance/evidence-log.md",
        "line_no": 1548,
        "line_sha256": "d76888acc2bb77dbedbc80ce4c54a9a79bdd9d71567c244a3b29b6832042b934",
        "snapshot_sha256": "72d1dd54d4724eca7ce6da95a22414a7d404340fa8eef44eecdcac2c8bb79f8f",
        "phrase": "状态命令刷新了索引里的文件时间缓存",
    },
}

#: The authorizing decision.  A note citing any other decision is invalid.
FACT_NOTE_DECISION = "DEC-563"

#: DEC-563 historical cutoff: only target rows dated on/before this day are
#: exempt (the frozen allowlist entry itself is dated 2026-12-08).
FACT_NOTE_CUTOFF = "2026-12-12"

_NOTE_TITLE = "事实依据检查豁免"
_INDEPENDENT_ROLES = frozenset(
    {"用户", "Design Reviewer", "Code Reviewer", "Release Reviewer"})
_EVD_ID_RE = re.compile(r"^EVD-[0-9]+$")
_DECISION_RE = re.compile(r"^DEC-[0-9]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NOTE_TARGET_RE = re.compile(r"^豁免目标\s*=\s*(\S+)$")
_NOTE_DECISION_RE = re.compile(r"^依据\s*=\s*(DEC-[0-9]+)$")
_NOTE_REASON_RE = re.compile(r"^理由\s*=\s*(.+)$", re.S)
_MIN_PHRASE_LENGTH = 6


class HelperError(Exception):
    """Ledger or argument failure — the caller must not apply exemptions."""


def _row_cells(line):
    return [cell.strip() for cell in line.rstrip("\r\n").split("|")]


def _row_evd(line):
    cells = _row_cells(line)
    if len(cells) < 2:
        return ""
    return cells[1] if _EVD_ID_RE.match(cells[1]) else ""


def _parse_row(line):
    """Parse one evidence row; returns None for non-evidence/shape-short rows.

    Canonical writer shape (governance_store.EVIDENCE_COLUMN_NAMES):
    id | task_ref | type | description | basis | artifacts | actor | date |
    gate | conclusion.  Legacy rows may carry a date in the task slot
    (``EVD-n | date | task | ...``); the actor is the cell before the first
    ISO date after the body.
    """
    cells = _row_cells(line)
    if len(cells) < 8:
        return None
    evd = cells[1]
    if not _EVD_ID_RE.match(evd):
        return None
    task_index = 2
    if _DATE_RE.match(cells[2]) and len(cells) > 3:
        task_index = 3
    if len(cells) < task_index + 4:
        return None
    date_index = None
    for index in range(task_index + 3, len(cells)):
        if _DATE_RE.match(cells[index]):
            date_index = index
            break
    if date_index is None or date_index == 0:
        return None
    return {
        "evd": evd,
        "task": cells[task_index],
        "title": cells[task_index + 1],
        "body": cells[task_index + 2],
        "actor": cells[date_index - 1],
        "date": cells[date_index],
    }


def _line_sha256(line):
    """Hash the normalized line: one trailing LF, CRLF folded to LF."""
    return hashlib.sha256(
        (line.rstrip("\r\n") + "\n").encode("utf-8")).hexdigest()


def _iso_date(value):
    """Return a real calendar date for a YYYY-MM-DD cell, else None.

    The shape regex alone accepts impossible dates (``9999-99-99``); the
    helper must judge dates by value, not by shape (G6 R0 P3-2).
    """
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _find_target(lines, evd, spec):
    """Return the unique target line index, or None when invalid.

    The target must be the ONLY row whose key cell is ``evd``: a second
    ``| EVD-2788 |`` row makes the exemption ambiguous and must fail closed
    (G6 R0 F1).  The frozen line number is provenance; the normalized line
    hash is the authority (R1-N7 fallback).
    """
    hits = [i for i, line in enumerate(lines) if _row_evd(line) == evd]
    if len(hits) != 1:
        return None
    index = hits[0]
    row = _parse_row(lines[index])
    if (row is None or row["task"] != spec["task"]
            or _line_sha256(lines[index]) != spec["line_sha256"]):
        return None
    return index


def _parse_note_body(body):
    """Return ``(target, decision, reason)`` or None.

    Exactly one structured target and one decision are required.  The
    target must be a single exact EVD id (wildcards, ranges and comma
    lists fail the shape).  The reason is the final segment so it may
    itself contain semicolons.
    """
    segments = re.split(r"[；;]", body, maxsplit=2)
    if len(segments) != 3:
        return None
    head, decision_segment, reason_segment = (seg.strip() for seg in segments)
    target_match = _NOTE_TARGET_RE.match(head)
    decision_match = _NOTE_DECISION_RE.match(decision_segment)
    reason_match = _NOTE_REASON_RE.match(reason_segment)
    if not target_match or not decision_match or not reason_match:
        return None
    target = target_match.group(1)
    if not _EVD_ID_RE.match(target):
        return None
    return target, decision_match.group(1), reason_match.group(1).strip()


def _read_ledger(root, ledger):
    path = Path(root) / ledger
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise HelperError(f"cannot read {ledger}: {exc}") from exc
    return text.split("\n")


def _validate_note(note):
    """Return ``(ok, detail)`` for one parsed annotation."""
    target = note["target"]
    spec = FROZEN_FACT_NOTES.get(target)
    if spec is None:
        return False, f"target {target} is not in the frozen allowlist"
    if spec["task"] != note["task"]:
        return False, (f"target {target} belongs to {spec['task']}, "
                       f"not {note['task']}")
    target_index = _find_target(note["lines"], target, spec)
    if target_index is None:
        return False, (f"target {target} is missing, not unique, or its line "
                       "hash does not match the frozen snapshot")
    target_row = _parse_row(note["lines"][target_index])
    if target_row is None:
        return False, f"target {target} row is unreadable"
    if note["index"] <= target_index:
        return False, "the note must appear after the target row"
    row = note["row"]
    # G6 R1 F1-R1: the annotation row's own EVD id must be unique too.
    # commit-msg removes scan lines by the ids this helper returns; a
    # same-id new row must never be removed with the note (fail-closed).
    note_id_hits = [line for line in note["lines"]
                    if _row_evd(line) == row["evd"]]
    if len(note_id_hits) != 1:
        return False, (f"note id {row['evd']} appears {len(note_id_hits)} "
                       "times in the ledger; it must be unique")
    note_date = _iso_date(row["date"])
    target_date = _iso_date(target_row["date"])
    if note_date is None or target_date is None:
        return False, "the note or target row has no valid calendar date"
    if note_date < target_date:
        return False, "the note date is earlier than the target row"
    cutoff = _iso_date(FACT_NOTE_CUTOFF)
    if cutoff is None or target_date > cutoff:
        return False, (f"target row date {target_row['date']} is later than "
                       f"the historical cutoff {FACT_NOTE_CUTOFF}")
    if row["actor"] not in _INDEPENDENT_ROLES:
        return False, (f"author {row['actor']!r} is not 用户 or an "
                       "independent review role")
    if row["actor"] == target_row["actor"]:
        return False, "the note author must differ from the target row author"
    if note["decision"] != FACT_NOTE_DECISION:
        return False, f"the note must cite {FACT_NOTE_DECISION}"
    phrase = spec["phrase"]
    if len(phrase) < _MIN_PHRASE_LENGTH or phrase not in note["reason"]:
        return False, "the reason must quote the frozen target phrase"
    return True, ""


def process(root, task):
    """Return ``(exemptions, diagnostics)`` for ``task``.

    ``exemptions`` is a sorted list of ``(target, annotation, decision)``.
    ``diagnostics`` carries human-readable invalid/duplicate lines; the
    caller forwards them to stderr.
    """
    entries = {evd: spec for evd, spec in FROZEN_FACT_NOTES.items()
               if spec["task"] == task}
    if not entries:
        return [], []

    lines_by_ledger = {}
    for spec in entries.values():
        if spec["ledger"] not in lines_by_ledger:
            lines_by_ledger[spec["ledger"]] = _read_ledger(root, spec["ledger"])

    notes = []
    diagnostics = []
    for ledger in sorted(lines_by_ledger):
        lines = lines_by_ledger[ledger]
        for index, line in enumerate(lines):
            row = _parse_row(line)
            if row is None or row["task"] != task or row["title"] != _NOTE_TITLE:
                continue
            parsed = _parse_note_body(row["body"])
            if parsed is None:
                diagnostics.append(
                    f"invalid fact-note in {ledger} line {index + 1}: "
                    "expected 豁免目标=<EVD-id>；依据=<DEC-id>；理由=<...>")
                continue
            target, decision, reason = parsed
            notes.append({"lines": lines, "index": index, "row": row,
                          "task": task, "target": target,
                          "decision": decision, "reason": reason})

    valid = {}
    for note in notes:
        ok, detail = _validate_note(note)
        if ok:
            valid.setdefault(note["target"], []).append(note)
        else:
            diagnostics.append(
                f"invalid fact-note for {note['target']} at line "
                f"{note['index'] + 1}: {detail}")

    exemptions = []
    for target in sorted(valid):
        group = valid[target]
        if len(group) > 1:
            diagnostics.append(f"duplicate fact-note for {target}")
            continue
        note = group[0]
        exemptions.append((target, note["row"]["evd"], note["decision"]))
    return exemptions, diagnostics


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="DEC-563 frozen fact-grounding note helper")
    parser.add_argument("--root", required=True,
                        help="project root that owns .governance/")
    parser.add_argument("--task", required=True,
                        help="task id of the evidence rows being scanned")
    parser.add_argument("--format", default="tsv",
                        help="output format (only 'tsv' is supported)")
    args = parser.parse_args(argv)
    if args.format != "tsv":
        print(f"fact-note helper: unsupported format {args.format!r}",
              file=sys.stderr)
        return 2
    try:
        exemptions, diagnostics = process(args.root, args.task)
    except HelperError as exc:
        print(f"fact-note helper: {exc}", file=sys.stderr)
        return 2
    for message in diagnostics:
        print(message, file=sys.stderr)
    for target, annotation, decision in exemptions:
        print(f"{target}\t{annotation}\t{decision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
