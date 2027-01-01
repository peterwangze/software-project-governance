"""Check 44 — Citation Origin（引用原件） domain check (0.104.0 D2 WARN → 0.105.0 D6 FAIL).

Scope (design §3): rows of three record classes in the ledger corpus:

1. decisions — ``decision-log.md`` + ``archive/decisions/*.md`` rows whose id
   matches ``^DEC-``;
2. review receipts — ``evidence-log.md`` + ``archive/evidence/*.md`` rows
   whose id matches ``^REVIEW-``;
3. closeout evidence — ``evidence-log.md`` + ``archive/evidence/*.md`` EVD
   rows whose **third table cell** (stage/type cell, e.g.
   ``| EVD-2647 | REL-109 | 治理收尾 | ...``) contains ``收尾`` or ``收口``.

Two date boundaries (design §7.5: "0.104.0 起对新增行 WARN，0.105.0 起升 FAIL
（沿用「覆盖率达标后单向升级」的既有做法）"), both injectable for tests:

* rows dated strictly after :data:`CITATION_ORIGIN_FAIL_DATE` are the **FAIL
  window** — every finding is a violation, ``issue_count`` counts them, and
  the engine totals them (class B);
* rows dated in ``(CITATION_ORIGIN_EFFECTIVE_DATE, CITATION_ORIGIN_FAIL_DATE]``
  are the **WARN window** — rows written while the posture was WARN are
  grandfathered: disclosed, never counted (the migration the D2 docstring
  asked D6 to plan);
* rows on or before the effective date are historical and only counted.

Rows without a parseable date are skipped and counted. ``--quick`` skips this
host full-only check (``HOST_CITATION_FULL_ONLY``).
"""

from __future__ import annotations

import datetime
import os

import citation_unit
import evidence_body
import index_corpus

#: Posture since FEAT-152 / D6 (0.105.0): FAIL. The D2 constants were flipped
#: together with registry.ADVISORY_SEGMENTS ("44" removed → BLOCKING floor),
#: release_gate_classes CHECK_CLASSES["44"] = "B" and the health section, which
#: now adds the violation count to the engine counter (``issue_count +=``).
POSTURE = "fail"
POSTURE_SEVERITY = "FAIL"
#: What the check contributes when it does NOT run (the ``--quick`` skip path).
#: The full path returns ``result["issue_count"]`` (violations) instead.
CITATION_ISSUE_COUNT = 0
DISPLAY_LIMIT = 8
#: Start of the WARN window (0.104.0 D2 effective date).
CITATION_ORIGIN_WARN_DATE = citation_unit.CITATION_ORIGIN_EFFECTIVE_DATE
#: Start of the FAIL window — the D6 implementation date. Rows dated on this
#: day were written under the WARN posture and stay WARN; anything later FAILs.
CITATION_ORIGIN_FAIL_DATE = "2027-01-01"
#: Back-compat alias (the D2 name for the WARN-window start).
CITATION_ORIGIN_EFFECTIVE_DATE = CITATION_ORIGIN_WARN_DATE
DETECTION_BOUNDARY = (
    "检测边界：仅校验 FAIL 日（" + CITATION_ORIGIN_FAIL_DATE + "）之后新增的 DEC/REVIEW/收尾 EVD 账本行，"
    "违规则计 issue 并 FAIL；WARN 窗口（" + CITATION_ORIGIN_WARN_DATE + " 之后至 FAIL 日，含）内写入的行"
    "只披露不计数（单向升级的迁移边界）；"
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
    return parsed if parsed is not None else CITATION_ORIGIN_WARN_DATE


def _fail_date(value):
    if isinstance(value, datetime.date):
        return value.isoformat()
    parsed = _date_or_none(value)
    return parsed if parsed is not None else CITATION_ORIGIN_FAIL_DATE


def _finding(row, target, reason, fingerprint=None, token=None, window="fail"):
    finding = {
        "path": str(row.get("source_path") or ""),
        "line": int(row.get("line_start") or 0),
        "target": target,
        "reason": reason,
        "fingerprint": fingerprint,
        "window": window,
        # B-class release scoping narrows findings to the release's tasks.
        "task_id": str(row.get("task_id") or ""),
    }
    if token is not None:
        finding["token"] = token
    return finding


def _empty_result(effective_date, fail_date, governance_present):
    stats = {
        "new_rows": 0,
        "fail_rows": 0,
        "warn_window_rows": 0,
        "references": 0,
        "passed": 0,
        "warnings": 0,
        "violations": 0,
        "skipped_historical": 0,
        "skipped_no_date": 0,
        "findings_total": 0,
        "findings_omitted": 0,
        "body_issues": 0,
    }
    return {
        "posture": POSTURE,
        "severity": "PASS",
        "issue_count": 0,
        "effective_date": effective_date,
        "fail_date": fail_date,
        "governance_present": governance_present,
        "stats": stats,
        "findings": [],
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
    }


def _severity(violations, warnings):
    if violations:
        return "FAIL"
    if warnings:
        return "WARN"
    return "PASS"


def check_citation_origin(root, effective_date=None, fail_date=None, *, ledger_index=None):
    """Run Check 44 read-only and return stats + findings.

    ``effective_date`` / ``fail_date`` override the WARN-window start and the
    FAIL-window start for tests.  ``ledger_index`` may inject a prebuilt
    ``citation_unit.load_ledger_index`` result.

    Rows dated after ``fail_date`` → violations (``issue_count`` counts them);
    rows in ``(effective_date, fail_date]`` → WARN window (disclosed, not
    counted); rows on or before ``effective_date`` → historical.
    """
    effective = _effective_date(effective_date)
    fail_from = _fail_date(fail_date)
    governance_root = resolve_governance_root(root)
    if not governance_root or not os.path.isdir(governance_root):
        return _empty_result(effective, fail_from, False)

    files = _scope_files(governance_root)
    rows = index_corpus.parse_corpus(governance_root, files)
    stats = _empty_result(effective, fail_from, True)["stats"]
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
        window = "warn" if row_date <= fail_from else "fail"
        stats["warn_window_rows" if window == "warn" else "fail_rows"] += 1
        new_rows.append((kind, row, window))

    if not new_rows:
        result = _empty_result(effective, fail_from, True)
        result["stats"] = stats
        return result

    ledger = ledger_index
    if ledger is None:
        ledger = citation_unit.load_ledger_index(governance_root)

    findings = []
    for _kind, row, window in new_rows:
        stats["new_rows"] += 1
        row_text = row.get("text") or ""
        cells = table_cells(row_text)
        body_findings = []
        # D11a (FEAT-148): an externalized closeout EVD row (or any row
        # carrying a body pointer) must be parsed from its resolved full
        # body, not the hot summary/pointer; a missing/mismatched body is an
        # explicit finding in the same date window.
        if len(cells) >= 5 and (
                evidence_body.find_pointer(cells[3])
                or evidence_body.find_pointer(cells[4])):
            resolved = evidence_body.resolve_row_fields(
                cells[3], cells[4], governance_root)
            cells[3] = resolved["description"]
            cells[4] = resolved["fact_basis"]
            row_text = "| " + " | ".join(cells) + " |"
            for issue in resolved["issues"]:
                stats["body_issues"] += 1
                body_findings.append((
                    0,
                    _finding(
                        row, issue.get("path") or "外置正文",
                        issue.get("text") or "外置正文缺失",
                        window=window)))
        parsed = citation_unit.parse_citations(
            row_text, own_id=row.get("id"))
        row_findings = list(body_findings)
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
                    fingerprint=reference.get("fingerprint"), window=window)))
        for issue in parsed["issues"]:
            row_findings.append((
                issue.get("offset", 0),
                _finding(
                    row, issue.get("target"), issue.get("reason"),
                    fingerprint=issue.get("fingerprint"),
                    token=issue.get("token"), window=window)))
        row_findings.sort(key=lambda item: item[0])
        findings.extend(item[1] for item in row_findings)

    violations = [finding for finding in findings if finding["window"] == "fail"]
    warnings = [finding for finding in findings if finding["window"] == "warn"]
    # Violations first in the display order: a FAIL must never be pushed out
    # of the bounded display by WARN-window noise.
    findings = violations + warnings
    stats["violations"] = len(violations)
    stats["warnings"] = len(warnings)
    stats["findings_total"] = len(findings)
    stats["findings_omitted"] = max(0, len(findings) - DISPLAY_LIMIT)
    return {
        "posture": POSTURE,
        "severity": _severity(len(violations), len(warnings)),
        "issue_count": len(violations),
        "effective_date": effective,
        "fail_date": fail_from,
        "governance_present": True,
        "stats": stats,
        "findings": findings,
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
    }
