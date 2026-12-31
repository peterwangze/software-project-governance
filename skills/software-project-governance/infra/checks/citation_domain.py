"""Check 44 — Citation Origin（引用原件） WARN-only domain check (0.104.0 D2).

Scope (design §3): rows of three record classes in the ledger corpus:

1. decisions — ``decision-log.md`` + ``archive/decisions/*.md`` rows whose id
   matches ``^DEC-``;
2. review receipts — ``evidence-log.md`` + ``archive/evidence/*.md`` rows
   whose id matches ``^REVIEW-``;
3. closeout evidence — ``evidence-log.md`` + ``archive/evidence/*.md`` EVD
   rows whose **third table cell** (stage/type cell, e.g.
   ``| EVD-2647 | REL-109 | 治理收尾 | ...``) contains ``收尾`` or ``收口``.

New-row boundary: the row date cell (``YYYY-MM-DD``) must be strictly later
than :data:`citation_unit.CITATION_ORIGIN_EFFECTIVE_DATE` (injectable through
``effective_date`` for tests).  Rows without a parseable date are skipped and
counted; rows on or before the effective date are historical and counted.

WARN-only in 0.104.0: findings never increment the engine ``issue_count``;
``--quick`` skips this host full-only check (``HOST_CITATION_FULL_ONLY``).
"""

from __future__ import annotations

import datetime
import os

import citation_unit
import index_corpus

#: Shared posture/severity/issue-count declarations for Check 44.  Flipping
#: the 0.104.0 WARN posture to D6 FAIL is NOT a single-constant edit: it
#: requires updating these constants together with registry.ADVISORY_SEGMENTS
#: (remove "44"), release_gate_classes CHECK_CLASSES["44"] and the health
#: section's severity/finalise wiring, and planning migration for rows written
#: during the WARN window.
POSTURE = "warn"
POSTURE_SEVERITY = "WARN"
CITATION_ISSUE_COUNT = 0
DISPLAY_LIMIT = 8
CITATION_ORIGIN_EFFECTIVE_DATE = citation_unit.CITATION_ORIGIN_EFFECTIVE_DATE
DETECTION_BOUNDARY = (
    "检测边界：仅校验有效日之后新增的 DEC/REVIEW/收尾 EVD 账本行；"
    "行内除本行编号外的编号 token 若为裸提（含关联任务、路径或叙述中的编号）"
    "报 bare_id；仅路径引用须匹配引用文法才校验，普通叙述路径不判违规；"
    "收尾判定仅看 EVD 行第三列是否含 收尾/收口。")

_DECISION_HOT = "decision-log.md"
_EVIDENCE_HOT = "evidence-log.md"


def resolve_governance_root(root):
    """Accept either a project root (containing .governance) or a gov root."""
    text = str(root or "").strip()
    if not text:
        return ""
    candidate = os.path.abspath(text)
    nested = os.path.join(candidate, ".governance")
    if os.path.isdir(nested):
        return nested
    if (os.path.isfile(os.path.join(candidate, _DECISION_HOT))
            or os.path.isfile(os.path.join(candidate, _EVIDENCE_HOT))):
        return candidate
    return nested


def _scope_files(governance_root):
    files = []
    for rel in index_corpus.corpus_files(governance_root):
        if rel in (_DECISION_HOT, _EVIDENCE_HOT):
            files.append(rel)
        elif rel.endswith(".md") and (
                rel.startswith("archive/decisions/")
                or rel.startswith("archive/evidence/")):
            files.append(rel)
    return files


def table_cells(text):
    core = str(text or "").strip()
    while core.startswith(">"):
        core = core[1:].lstrip()
    if not core.startswith("|"):
        return []
    body = core[1:]
    if body.endswith("|"):
        body = body[:-1]
    if not body:
        return []
    return [cell.strip() for cell in body.split("|")]


def _closeout_marker(row):
    cells = table_cells(row.get("text"))
    if len(cells) < 3:
        return False
    return ("收尾" in cells[2]) or ("收口" in cells[2])


def scope_kind(row):
    """Classify one parsed row into the three Check 44 record classes."""
    source = str(row.get("source_path") or "")
    row_id = str(row.get("id") or "")
    in_decisions = source == _DECISION_HOT or source.startswith("archive/decisions/")
    in_evidence = source == _EVIDENCE_HOT or source.startswith("archive/evidence/")
    if in_decisions and row_id.startswith("DEC-"):
        return "decision"
    if in_evidence and row_id.startswith("REVIEW-"):
        return "review"
    if in_evidence and row_id.startswith("EVD-") and _closeout_marker(row):
        return "closeout-evidence"
    return None


def _date_or_none(value):
    text = str(value or "").strip()
    if not citation_unit.DATE_RE.match(text):
        return None
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _effective_date(value):
    if isinstance(value, datetime.date):
        return value.isoformat()
    parsed = _date_or_none(value)
    return parsed if parsed is not None else CITATION_ORIGIN_EFFECTIVE_DATE


def _finding(row, target, reason, fingerprint=None, token=None):
    finding = {
        "path": str(row.get("source_path") or ""),
        "line": int(row.get("line_start") or 0),
        "target": target,
        "reason": reason,
        "fingerprint": fingerprint,
    }
    if token is not None:
        finding["token"] = token
    return finding


def _empty_result(effective_date, governance_present):
    stats = {
        "new_rows": 0,
        "references": 0,
        "passed": 0,
        "warnings": 0,
        "skipped_historical": 0,
        "skipped_no_date": 0,
        "findings_total": 0,
        "findings_omitted": 0,
    }
    return {
        "posture": POSTURE,
        "severity": POSTURE_SEVERITY,
        "issue_count": CITATION_ISSUE_COUNT,
        "effective_date": effective_date,
        "governance_present": governance_present,
        "stats": stats,
        "findings": [],
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
    }


def check_citation_origin(root, effective_date=None, *, ledger_index=None):
    """Run Check 44 read-only and return stats + findings (WARN-only).

    ``effective_date`` overrides the new-row boundary for tests.  ``ledger_index``
    may inject a prebuilt ``citation_unit.load_ledger_index`` result.
    """
    effective = _effective_date(effective_date)
    governance_root = resolve_governance_root(root)
    if not governance_root or not os.path.isdir(governance_root):
        return _empty_result(effective, False)

    files = _scope_files(governance_root)
    rows = index_corpus.parse_corpus(governance_root, files)
    stats = {
        "new_rows": 0,
        "references": 0,
        "passed": 0,
        "warnings": 0,
        "skipped_historical": 0,
        "skipped_no_date": 0,
        "findings_total": 0,
        "findings_omitted": 0,
    }
    new_rows = []
    for row in rows:
        kind = scope_kind(row)
        if kind is None:
            continue
        row_date = _date_or_none(row.get("date"))
        if row_date is None:
            stats["skipped_no_date"] += 1
            continue
        if row_date <= effective:
            stats["skipped_historical"] += 1
            continue
        new_rows.append((kind, row))

    if not new_rows:
        result = _empty_result(effective, True)
        result["stats"]["skipped_historical"] = stats["skipped_historical"]
        result["stats"]["skipped_no_date"] = stats["skipped_no_date"]
        return result

    ledger = ledger_index
    if ledger is None:
        ledger = citation_unit.load_ledger_index(governance_root)

    findings = []
    for _kind, row in new_rows:
        stats["new_rows"] += 1
        parsed = citation_unit.parse_citations(
            row.get("text") or "", own_id=row.get("id"))
        row_findings = []
        for reference in parsed["references"]:
            stats["references"] += 1
            ok, reason = citation_unit.validate_reference(
                reference, governance_root, ledger)
            if ok:
                stats["passed"] += 1
                continue
            row_findings.append((
                reference.get("offset", 0),
                _finding(
                    row, reference.get("target"), reason,
                    fingerprint=reference.get("fingerprint"))))
        for issue in parsed["issues"]:
            row_findings.append((
                issue.get("offset", 0),
                _finding(
                    row, issue.get("target"), issue.get("reason"),
                    fingerprint=issue.get("fingerprint"),
                    token=issue.get("token"))))
        row_findings.sort(key=lambda item: item[0])
        findings.extend(item[1] for item in row_findings)

    stats["warnings"] = len(findings)
    stats["findings_total"] = len(findings)
    stats["findings_omitted"] = max(0, len(findings) - DISPLAY_LIMIT)
    return {
        "posture": POSTURE,
        "severity": POSTURE_SEVERITY,
        "issue_count": CITATION_ISSUE_COUNT,
        "effective_date": effective,
        "governance_present": True,
        "stats": stats,
        "findings": findings,
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
    }
