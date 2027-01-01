"""Check 45 — External Evidence Body Existence & Fingerprint (FEAT-148 / 0.105.0 D11a).

Scans the hot evidence ledger and the archived evidence volumes for rows
carrying D11a external-body pointers (``materials/<task>/artifacts/<op>.json
（sha256 <64hex>）``), verifies every pointed file exists under the
governance root and its SHA-256 equals the pointer fingerprint.

Posture (design §7.1): **FAIL for rows added since the D11 effective date**
(rows dated strictly after :data:`EXTERNAL_BODY_EFFECTIVE_DATE`); rows dated
on/before it are historical and disclosed as WARN-only (not counted).
Reverse reconciliation: an artifact file under ``materials/*/artifacts/``
that no scanned row references is reported as WARN and never deleted
(report-only, at-most-once).

Read-only; stdlib + ``index_corpus`` + ``evidence_body`` only (3.9
compatible).
"""

from __future__ import annotations

import datetime
import os

import evidence_body
import index_corpus

#: FAIL window starts strictly after this date.  D11 was scheduled for
#: 0.104.0 and deferred to 0.105.0 (DEC-699); rows added from 0.105.0 onward
#: (2027-01-01+) FAIL.  Tests inject their own date.
EXTERNAL_BODY_EFFECTIVE_DATE = "2026-12-31"

POSTURE = "fail"
POSTURE_SEVERITY = "FAIL"
INTERNAL_BODY_ISSUE_COUNT = 0
DISPLAY_LIMIT = 8

DETECTION_BOUNDARY = (
    "检测边界：扫描 evidence-log.md 与 archive/evidence/*.md 中带外置正文"
    "指针的账本行；逐条核对 .governance/ 下的正文文件存在且整文件 SHA-256 "
    "与行内指纹一致；日期晚于 " + EXTERNAL_BODY_EFFECTIVE_DATE + " 的新增行"
    "违规计 issue 并 FAIL；该日及之前的行只披露不计数；materials/*/artifacts/ "
    "下无任何行引用的正文文件只报 WARN、不删除（逆向核对）。")


def resolve_governance_root(root):
    text = str(root or "").strip()
    if not text:
        return ""
    candidate = os.path.abspath(text)
    nested = os.path.join(candidate, ".governance")
    if os.path.isdir(nested):
        return nested
    if os.path.isfile(os.path.join(candidate, "evidence-log.md")):
        return candidate
    return nested


def _date_or_none(value):
    raw = str(value or "").strip()
    if len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
        return None
    try:
        datetime.date.fromisoformat(raw)
    except ValueError:
        return None
    return raw


def _scope_files(governance_root):
    files = []
    if os.path.isfile(os.path.join(governance_root, "evidence-log.md")):
        files.append("evidence-log.md")
    archive = os.path.join(governance_root, "archive", "evidence")
    if os.path.isdir(archive):
        for name in sorted(os.listdir(archive)):
            if name.endswith(".md"):
                files.append("archive/evidence/" + name)
    return files


def _artifact_files(governance_root):
    found = []
    materials = os.path.join(governance_root, "materials")
    if not os.path.isdir(materials):
        return found
    try:
        names = sorted(os.listdir(materials))
    except OSError:
        return found
    for name in names:
        art_dir = os.path.join(materials, name, "artifacts")
        if not os.path.isdir(art_dir):
            continue
        try:
            files = sorted(os.listdir(art_dir))
        except OSError:
            continue
        for filename in files:
            if filename.endswith(".json"):
                found.append("materials/%s/artifacts/%s" % (name, filename))
    return found


def _finding(row, source_path, pointer, status, detail,
             expected=None, actual=None, window="fail"):
    return {
        "path": source_path,
        "line": int(row.get("line_start") or 0),
        "id": str(row.get("id") or ""),
        "task_id": str(row.get("task_id") or ""),
        "pointer": pointer,
        "status": status,
        "detail": detail,
        "expected_sha256": expected,
        "actual_sha256": actual,
        "window": window,
    }


def _empty_stats():
    return {
        "rows_scanned": 0,
        "pointer_rows": 0,
        "pointers": 0,
        "verified": 0,
        "missing": 0,
        "fingerprint_mismatch": 0,
        "invalid": 0,
        "historical_rows": 0,
        "skipped_no_date": 0,
        "unreferenced_artifacts": 0,
        "findings_total": 0,
        "findings_omitted": 0,
    }


def check_external_evidence_body(root, *, effective_date=None,
                                 governance_root=None):
    """Run Check 45 read-only and return stats/findings.

    ``effective_date`` overrides the FAIL-window boundary (testing).
    """
    boundary = _date_or_none(effective_date) if effective_date else \
        EXTERNAL_BODY_EFFECTIVE_DATE
    effective = boundary or EXTERNAL_BODY_EFFECTIVE_DATE
    gov_root = governance_root or resolve_governance_root(root)
    stats = _empty_stats()
    result = {
        "posture": POSTURE,
        "severity": "PASS",
        "issue_count": 0,
        "effective_date": effective,
        "governance_present": bool(gov_root and os.path.isdir(gov_root)),
        "stats": stats,
        "findings": [],
        "unreferenced": [],
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
    }
    if not result["governance_present"]:
        return result

    files = _scope_files(gov_root)
    errors = []
    rows = index_corpus.parse_corpus(gov_root, files, errors=errors)
    findings = []
    referenced = set()
    for row in rows:
        text = row.get("text") or ""
        pointers = evidence_body.find_pointers(text)
        if not pointers:
            continue
        row_id = str(row.get("id") or "")
        is_evd = row_id.startswith("EVD-")
        if not is_evd:
            # Non-EVD rows are still scanned if they carry a pointer.
            pass
        stats["rows_scanned"] += 1
        stats["pointer_rows"] += 1
        row_date = _date_or_none(row.get("date"))
        if row_date is None:
            # D11a/B4 fail-closed: a pointer can only have been written by
            # the new writer; an undated/malformed-date pointer row cannot
            # prove historical status, so it counts as FAIL, never WARN.
            stats["skipped_no_date"] += 1
            window = "fail"
        elif row_date <= effective:
            stats["historical_rows"] += 1
            window = "historical"
        else:
            window = "fail"
        for pointer in pointers:
            stats["pointers"] += 1
            referenced.add(pointer["path"])
            body = evidence_body.read_external_body(gov_root, pointer)
            status = body.get("status")
            if status == "ok":
                stats["verified"] += 1
                continue
            if status == "missing":
                stats["missing"] += 1
            elif status == "fingerprint_mismatch":
                stats["fingerprint_mismatch"] += 1
            else:
                stats["invalid"] += 1
            findings.append(_finding(
                row, row.get("source_path") or "", pointer["path"],
                status, body.get("detail") or status,
                expected=pointer["sha256"],
                actual=body.get("actual_sha256"), window=window))

    # Reverse reconciliation: artifact files referenced by NO scanned row.
    unreferenced = []
    for rel in _artifact_files(gov_root):
        if rel not in referenced:
            unreferenced.append({"path": rel, "status": "unreferenced"})
    stats["unreferenced_artifacts"] = len(unreferenced)

    counted = [item for item in findings if item["window"] == "fail"]
    historical_findings = [
        item for item in findings if item["window"] != "fail"]
    stats["findings_total"] = len(findings)
    stats["findings_omitted"] = max(0, len(findings) - DISPLAY_LIMIT)
    # Full findings/unreferenced lists are returned for release-scope
    # narrowing and accurate counting; DISPLAY_LIMIT is applied only by
    # the rendering layer (section 45).
    result["findings"] = findings
    result["unreferenced"] = unreferenced
    result["issue_count"] = len(counted)
    if counted:
        result["severity"] = "FAIL"
    elif historical_findings or unreferenced:
        result["severity"] = "WARN"
    return result
