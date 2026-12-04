"""FEAT-061 — INDEPENDENT migration/recovery verifier (Layer 6).

Independence contract (version-plan 0.88.0 §1 独立性操作化三条 + DEC-237
C1-ARCH-04/10):

  ① 比对裁决一律用切换前旧 md 解析器 — this module MIRRORS the
     pre-cutover parser semantics (governance_store._split_row code-span
     splitter + the engine's row-anchored ID scan) instead of importing
     them, and NEVER imports the new implementation.
  ② 校验器用切换前版本 — this script is self-contained (stdlib only) and
     runs as a SUBPROCESS of the controller so its execution environment
     never contains the new modules; the environment report below proves
     it (loaded-module summary + forbidden-import assertion).
  ③ 独立性声明作为证明包必填节 — ``verify`` emits the declaration with
     shared dependencies AND residual risks, never a bare "独立：是".

FORBIDDEN imports (asserted at runtime): decision_repository,
decision_migration, governance_store, verify_workflow.  If any of them
appears in ``sys.modules`` the environment gate FAILS the verdict — the
verifier must not be able to prove the new implementation with the new
implementation.

Mirrored-parser provenance: the row splitter below is a VERBATIM semantic
copy of the pre-FEAT-061 writer splitter (code-span aware, no
backslash-escape support, leading/trailing empty parts dropped, cells
stripped) and the record anchor mirrors the engine's row-anchored
``PREFIX-(\\d+)`` scan.  Drift between this mirror and the original is not
a weakness — the equivalence proof REQUIRES the two independent parsers
to agree; a disagreement blocks the migration (共同盲区检出).

Commands (own composition root; exit 0 = PASS, 1 = FAIL — a distinct
scale from the writer families, documented here):

    sample         independent read-only origin-manifest production
                   (retained; overwriting refuses — re-sampling means a
                   NEW migration id, ARCH-03)
    verify         three-class integrity proof + full-input coverage +
                   ops reconciliation → verdict JSON (stdout)
    reverse-check  old-parser re-parse of a rollback export must equal
                   the JSON records (ARCH-07 reverse representability)
    negative-suite seven injected-fault cases, each MUST be rejected by
                   its gate (ARCH-04 负向验收)
    environment    the frozen execution-environment report (ARCH-04)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

FORBIDDEN_MODULES = (
    "decision_repository",
    "decision_migration",
    "governance_store",
    "verify_workflow",
)

MD_FILE_NAME = "decision-log.md"
STORE_FILE_NAME = "decision-store.json"
OPS_LEDGER_NAME = "governance-store-ops.json"
DEC_PREFIX = "DEC-"

# ── OLD md parser mirror (pre-cutover semantics — see provenance above) ─────


def _split_row_legacy(line: str):
    """VERBATIM mirror of the pre-FEAT-061 writer splitter (code-span
    aware, no backslash-escape support; leading/trailing empty parts of
    the ``| … |`` form dropped; cells stripped)."""
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    cells = []
    buf = []
    in_code = False
    end = len(stripped) - 1 if stripped.endswith("|") else len(stripped)
    i = 1
    while i < end:
        ch = stripped[i]
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


#: Record anchor mirror — the engine's row-anchored semantics
#: (``DEC-(\d+)\b``): a first cell like ``DEC-194 〔勘〕`` anchors as the
#: canonical id DEC-194 (勘正 annotation rows are records, never
#: unresolved); cells/row_raw stay verbatim.
_DEC_ANCHOR_RE = re.compile(r"^(DEC-\d+)\b")


def _record_id_of(cells):
    """Row-anchored DEC id extraction (engine caliber — see the anchor
    mirror note above)."""
    if not cells:
        return None
    match = _DEC_ANCHOR_RE.match(cells[0])
    return match.group(1) if match else None


_ARCHIVED_ERRATUM = re.compile(r"(DEC-[0-9]+)([①-⑳])(?:（(?:勘误|补记)(?:[，、][^（）]+)?）)?")


def classify_lines_legacy(text: str) -> list:
    """The OLD parser's classification of every line (independent
    implementation of the ARCH-05 coverage face)."""
    items = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            items.append({"kind": "content", "line_no": line_no,
                          "text": line})
            continue
        cells = _split_row_legacy(line)
        if not cells:
            items.append({"kind": "unresolved", "line_no": line_no,
                          "text": line,
                          "reason": "pipe row splits to zero cells"})
            continue
        if cells and all(cell and set(cell) <= set("-: ") for cell in cells):
            items.append({"kind": "table_separator", "line_no": line_no,
                          "text": line, "cells": cells})
            continue
        record_id = _record_id_of(cells)
        if record_id is not None:
            items.append({"kind": "record", "line_no": line_no,
                          "id": record_id, "cells": cells,
                          "row_raw": line})
            continue
        historical = _ARCHIVED_ERRATUM.fullmatch(cells[0]) if len(cells) == 5 else None
        if historical:
            parent, ordinal = historical.groups()
            items.append({"kind": "erratum", "line_no": line_no, "text": line,
                          "id": parent + ordinal, "parent_id": parent})
            continue
        if "编号" in cells[0] or cells[0].lower() == "id":
            items.append({"kind": "table_header", "line_no": line_no,
                          "text": line, "cells": cells})
            continue
        items.append({
            "kind": "unresolved", "line_no": line_no, "text": line,
            "reason": f"pipe row without a {DEC_PREFIX} anchor or header "
                      f"signature (first cell {cells[0]!r})",
        })
    return items


# ── environment report (ARCH-04) ────────────────────────────────────────────


def _script_digest() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _git_head_digest(root: Path):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15)
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def environment_report(root: Path) -> dict:
    """The frozen execution-environment summary + the forbidden-import
    gate (a verdict produced with the new implementation importable is
    self-signed — rejected)."""
    loaded_forbidden = [name for name in FORBIDDEN_MODULES
                        if name in sys.modules]
    loaded_top = sorted({
        name.split(".", 1)[0] for name in list(sys.modules)
        if not name.startswith("_") and "." not in name
    })
    return {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "cwd": str(Path.cwd()),
        "git_commit_digest": _git_head_digest(root),
        "verifier_script_sha256": _script_digest(),
        "loaded_modules_top_level": loaded_top,
        "forbidden_modules_loaded": loaded_forbidden,
        "dependency_declaration": "stdlib-only (argparse/hashlib/json/"
                                  "platform/subprocess/sys/tempfile/"
                                  "datetime/pathlib) — no third-party "
                                  "dependency, no new-implementation import",
    }


def _env_gate(report: dict) -> list:
    issues = []
    if report.get("forbidden_modules_loaded"):
        issues.append(
            "forbidden modules present in the verifier environment: "
            + ", ".join(report["forbidden_modules_loaded"])
            + " — the verdict would be self-signed (ARCH-04)")
    return issues


# ── data gates (the three-class integrity proof, ARCH-03) ───────────────────


def _read_json_or_fail(path: Path, issues: list, what: str):
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        issues.append(f"{what}: {path} does not exist")
    except OSError as exc:
        issues.append(f"{what}: {path} could not be read ({exc})")
    except (ValueError, UnicodeDecodeError) as exc:
        issues.append(f"{what}: {path} is not valid UTF-8 JSON ({exc})")
    return None


def check_input_integrity(gov_dir: Path, manifest: dict,
                          migration_id: str, archive=None) -> dict:
    """Class A — 原始文件集合完整性: the retained origin manifest must
    still describe the CURRENT md bytes (independent re-sample; a
    mismatch demands a NEW migration id, never a silent re-pin)."""
    md_path = gov_dir / MD_FILE_NAME
    current = hashlib.sha256(md_path.read_bytes()).hexdigest()
    files = manifest.get("files") or {}
    md_entry = files.get(MD_FILE_NAME) or {}
    archived = {name: entry for name, entry in files.items() if name.startswith("archive/")}
    _, actual_archive, archive_issues = archive if archive is not None else _decision_archive(gov_dir)
    ok = (md_entry.get("sha256") == current and manifest.get("migration_id") == migration_id
          and archived == actual_archive and not archive_issues)
    return {
        "class": "A_原始文件集合完整性",
        "archive_files_sampled": len(archived),
        "archive_issues": archive_issues,
        "verdict": "PASS" if ok else "FAIL",
        "manifest_md_sha256": md_entry.get("sha256"),
        "resampled_md_sha256": current,
        "manifest_migration_id": manifest.get("migration_id"),
        "requested_migration_id": migration_id,
        "detail": None if ok else
                  "re-sample diverges from the retained origin manifest — "
                  "restart the migration under a NEW migration id "
                  "(ARCH-03; 冻结起点不得被切换程序覆盖或重钉)",
    }


def _document_differences(md_items, store_items, md_by_id):
    if not isinstance(store_items, list) or len(md_items) != len(store_items):
        return [{"diff": "ordered document item count differs"}]
    diffs = []
    seen_errata = set()
    for position, (source, target) in enumerate(zip(md_items, store_items), 1):
        kind = source["kind"]
        if (not isinstance(target, dict) or target.get("kind") != kind
                or target.get("id") != source.get("id")
                or target.get("text") != source.get("text") or kind == "unresolved"):
            diffs.append({"line": position, "diff": "ordered document item diverges"})
        elif kind == "erratum":
            erratum_id = source["id"]
            parent = source["parent_id"]
            note = target.get("acceptance")
            if (target.get("parent_id") != parent or len(md_by_id.get(parent, ())) != 1
                    or erratum_id in seen_errata or not isinstance(note, str) or not note.strip()):
                diffs.append({"id": erratum_id, "line": position,
                              "diff": "erratum requires an explicit note and one unambiguous parent"})
            seen_errata.add(erratum_id)
    return diffs


def check_logical_equivalence(md_items: list, store_doc: dict) -> dict:
    """Class B — 逻辑记录等价性: old-parser md records vs shadow JSON
    records — ID multiset equality + per-ID ORDERED cells comparison
    (duplicates — the real file carries legitimate 勘正 pairs — must
    match positionally on BOTH sides; a dict-by-id compare would silently
    skip the first of a pair).  Any content difference is a FAILED
    conversion (历史勘正不得混入格式转换), never a normalization
    opportunity."""
    md_records = [item for item in md_items if item["kind"] == "record"]
    store_records = store_doc.get("records")
    if not isinstance(store_records, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("id"), str)
            or not isinstance(row.get("cells"), list) for row in store_records):
        return {"verdict": "FAIL", "detail": "malformed store records", "diffs": []}

    def grouped(records):
        order = []
        by_id = {}
        for record in records:
            dec_id = record["id"]
            if dec_id not in by_id:
                order.append(dec_id)
                by_id[dec_id] = []
            by_id[dec_id].append(record)
        return order, by_id

    md_order, md_by_id = grouped(md_records)
    store_order, store_by_id = grouped(
        [{**r, "id": r.get("id")} for r in store_records])
    dup_store = sorted(i for i in store_order if len(store_by_id[i]) > 1)
    dup_md = sorted(i for i in md_order if len(md_by_id[i]) > 1)
    diffs = _document_differences(md_items, store_doc.get("items"), md_by_id)
    if [row["id"] for row in md_records] != [row["id"] for row in store_records]:
        diffs.append({"diff": "ordered decision record IDs diverge"})
    duplicate_notes = store_doc.get("duplicate_acceptances") or {}
    if not isinstance(duplicate_notes, dict) or any(
            not isinstance(duplicate_notes.get(key), str) or not duplicate_notes[key].strip()
            for key in dup_md):
        diffs.append({"diff": "duplicate decisions require explicit per-ID notes"})
    md_ids = set(md_by_id)
    store_ids = set(store_by_id)
    for dec_id in sorted(md_ids - store_ids):
        diffs.append({"id": dec_id,
                      "diff": "missing in JSON store (deleted row?)"})
    for dec_id in sorted(store_ids - md_ids):
        diffs.append({"id": dec_id,
                      "diff": "extra in JSON store (fabricated row?)"})
    for dec_id in sorted(md_ids & store_ids):
        if len(md_by_id[dec_id]) != len(store_by_id[dec_id]):
            diffs.append({
                "id": dec_id,
                "diff": f"occurrence count differs (md "
                        f"{len(md_by_id[dec_id])} vs store "
                        f"{len(store_by_id[dec_id])})",
            })
            continue
        for position, (md_item, st_record) in enumerate(
                zip(md_by_id[dec_id], store_by_id[dec_id])):
            md_cells = md_item["cells"]
            st_cells = st_record.get("cells")
            if len(md_cells) not in (5, 11):
                note = st_record.get("variant_acceptance")
                if not isinstance(note, str) or not note.strip():
                    diffs.append({"id": dec_id, "occurrence": position,
                                  "diff": "variant row requires an explicit note"})
            if st_cells != md_cells:
                diff_cells = [
                    {"index": i, "md": (md_cells[i] if i < len(md_cells)
                                        else None),
                     "store": (st_cells[i] if st_cells
                               and i < len(st_cells) else None)}
                    for i in range(max(len(md_cells),
                                       len(st_cells) if st_cells else 0))
                    if (md_cells[i] if i < len(md_cells) else None)
                    != (st_cells[i] if st_cells and i < len(st_cells)
                        else None)
                ]
                diffs.append({"id": dec_id, "occurrence": position,
                              "diff": "cell content diverges",
                              "cells": diff_cells})
            if st_record.get("row_raw") != md_item["row_raw"]:
                diffs.append({"id": dec_id, "occurrence": position,
                              "diff": "row_raw not verbatim (byte "
                                      "fidelity would be lost)"})
    ok = not diffs and dup_md == dup_store
    return {
        "class": "B_逻辑记录等价性",
        "verdict": "PASS" if ok else "FAIL",
        "md_record_count": len(md_records),
        "store_record_count": len(store_records),
        "duplicate_ids_md": dup_md,
        "duplicate_ids_store": dup_store,
        "diffs": diffs,
        "detail": None if ok else
                  "format conversion must be a pure format change — every "
                  "diff above is a content divergence and blocks the "
                  "migration (历史勘正不得混入格式转换)",
    }


_DECISION_ARCHIVE_REF = re.compile(r"archive/decisions/[A-Za-z0-9_.~-]+[.]md")
_DECISION_INDEX_ROW = re.compile(r"\|\s*(DEC-[0-9]+)\s*\|.+\|\s*(.*?)\s*\|\s*")
_ARCHIVE_DECISION_HEADER = re.compile(r"##\s+(DEC-[0-9]+):.*")
_DECISION_OP_MARKER = re.compile(
    r"[（(]机器写入：governance-store decision-append (op-[0-9a-f]+)[；;]schema v1"
    r"(?:[；;]premise=\{[^{}]+\})?[）)]\s*$"
)


def _snapshot_entry(raw):
    return {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def _decision_archive(gov_dir):
    """Read the registered DEC volumes and exact ID→volume edges independently."""
    issues = []
    files = {}
    witnesses = defaultdict(list)
    index = gov_dir / "archive/index.md"
    volumes = gov_dir / "archive/decisions"
    refs = defaultdict(set)

    def read(path):
        try:
            if path.resolve() != gov_dir.resolve() / path.relative_to(gov_dir):
                raise ValueError("archive path traverses a link")
            raw = path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, ValueError, RuntimeError) as exc:
            issues.append(f"{path.relative_to(gov_dir).as_posix()}: {exc}")
            return ""
        files[path.relative_to(gov_dir).as_posix()] = _snapshot_entry(raw)
        return text

    if index.exists() or index.is_symlink():
        inside = False
        for line in read(index).splitlines():
            if line.startswith("## "):
                inside = line.strip() == "## Decision 索引"
                continue
            if not inside or not line.lstrip().startswith("|"):
                continue
            match = _DECISION_INDEX_ROW.fullmatch(line.strip())
            if match is None:
                cells = _split_row_legacy(line)
                if (cells and cells[0] == "Decision ID") or (
                        cells and all(cell and set(cell) <= set("-: ") for cell in cells)):
                    continue
                issues.append("malformed decision index row")
                continue
            dec_id, ref = match.groups()
            if not _DECISION_ARCHIVE_REF.fullmatch(ref):
                issues.append(f"{dec_id}: invalid decision archive path {ref!r}")
                continue
            if dec_id in refs[ref]:
                issues.append(f"{dec_id}: duplicate decision index row for {ref}")
            refs[ref].add(dec_id)
    listed = {path.relative_to(gov_dir).as_posix() for path in volumes.glob("*.md")}
    if listed and not index.exists():
        issues.append("decision archive volumes exist without an archive index")

    for ref in sorted(listed | refs.keys()):
        path = gov_dir / ref
        current_id = None
        original_row_seen = False
        for number, line in enumerate(read(path).splitlines(), 1):
            if line.startswith("## "):
                header = _ARCHIVE_DECISION_HEADER.fullmatch(line)
                current_id = header[1] if header else None
                original_row_seen = False
            if not line.startswith("> |"):
                continue
            cells = _split_row_legacy(line[2:])
            row_id = _record_id_of(cells)
            is_original = not original_row_seen
            original_row_seen = original_row_seen or row_id is not None
            marker = _DECISION_OP_MARKER.search(cells[4]) if len(cells) == 5 else None
            if marker is None:
                continue
            if not is_original or current_id is None or current_id != row_id or current_id not in refs[ref]:
                issues.append(f"{ref}:{number}: decision operation lacks a matching indexed section")
                continue
            witnesses[marker[1]].append(f"{ref}:{number}")
    return witnesses, files, issues


def check_ops_integrity(gov_dir: Path, md_items: list, archive=None) -> dict:
    """Class C — each committed append has exactly one registered row witness."""
    issues = []
    ledger_path = gov_dir / OPS_LEDGER_NAME
    ledger = (_read_json_or_fail(ledger_path, issues, "ops ledger")
              if ledger_path.exists() or ledger_path.is_symlink() else {"operations": {}})
    operations = ledger.get("operations") if isinstance(ledger, dict) else None
    if not isinstance(operations, dict):
        issues.append("ops ledger operations must be an object")
        operations = {}
    cold_witnesses, _, archive_issues = archive if archive is not None else _decision_archive(gov_dir)
    hot_witnesses = Counter()
    for item in md_items:
        cells = item.get("cells", ())
        if item["kind"] == "record" and len(cells) == 5:
            marker = _DECISION_OP_MARKER.search(cells[4])
            if marker:
                hot_witnesses[marker[1]] += 1
    append_ops = {
        op_id: entry for op_id, entry in operations.items()
        if isinstance(entry, dict) and entry.get("command") == "decision-append"
    }
    total = {op_id: hot_witnesses[op_id] + len(cold_witnesses.get(op_id, ())) for op_id in append_ops}
    missing = sorted(op_id for op_id, count in total.items() if count == 0)
    duplicates = sorted(op_id for op_id, count in total.items() if count > 1)
    pending = sorted(op_id for op_id, entry in append_ops.items() if entry.get("status") != "ok")
    ok = not (issues or archive_issues or missing or duplicates or pending)
    return {
        "class": "C_已提交操作完整性",
        "verdict": "PASS" if ok else "FAIL",
        "decision_append_ops_total": len(append_ops),
        "ops_reconciled": sum(count == 1 for count in total.values()),
        "ops_reconciled_hot": sum(total[op_id] == hot_witnesses[op_id] == 1 for op_id in total),
        "ops_reconciled_cold": sum(total[op_id] == 1 and not hot_witnesses[op_id] for op_id in total),
        "ops_missing_in_world": missing,
        "ops_duplicate_in_world": duplicates,
        "ops_pending": pending,
        "archive_issues": archive_issues,
        "ledger_issues": issues,
        "detail": None if ok else "each committed append needs exactly one valid hot or indexed cold witness",
    }

def _verified_lock_dispositions(gov_dir, migration_id, issues):
    """Independently bind the frozen operator disposition to both complete ops records."""
    state_path = gov_dir / ".decision-store-state.json"
    if not state_path.exists() and not state_path.is_symlink():
        return None
    state = _read_json_or_fail(state_path, issues, "decision authority state")
    if not isinstance(state, dict):
        return None
    frozen = state.get("frozen")
    if not isinstance(frozen, dict) or "lock_dispositions" not in frozen:
        return None
    witness = frozen["lock_dispositions"]
    ledger = _read_json_or_fail(gov_dir / OPS_LEDGER_NAME, issues, "lock dispositions ops")
    operations = ledger.get("operations") if isinstance(ledger, dict) else None
    if (state.get("migration_id") != migration_id or not isinstance(witness, dict)
            or not isinstance(witness.get("entries"), list) or not witness["entries"]
            or not isinstance(operations, dict)):
        issues.append("malformed or foreign frozen lock dispositions")
        return None
    for entry in witness["entries"]:
        if not isinstance(entry, dict):
            issues.append("malformed frozen lock disposition entry")
            continue
        for id_key, digest_key in (("operation_id", "operation_sha256"),
                                   ("release_operation_id", "release_sha256")):
            op_id = entry.get(id_key)
            doc = operations.get(op_id) if isinstance(op_id, str) else None
            if not isinstance(doc, dict):
                issues.append(f"lock disposition references missing operation {op_id!r}")
                continue
            canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != entry.get(digest_key):
                issues.append(f"lock disposition operation digest drifted: {op_id}")
    return witness


def check_coverage(md_items: list) -> dict:
    """ARCH-05 — 全输入覆盖: every line has a parse destination; ANY
    unresolved line blocks (解析不明行阻断)."""
    counts = {}
    unresolved = []
    for item in md_items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        if item["kind"] == "unresolved":
            unresolved.append({"line": item["line_no"],
                               "reason": item["reason"],
                               "text": item["text"][:160]})
    ok = not unresolved
    return {
        "class": "全输入覆盖",
        "verdict": "PASS" if ok else "FAIL",
        "line_classification_counts": counts,
        "unresolved_lines": unresolved,
        "detail": None if ok else
                  "every candidate line needs a source position and a "
                  "parse destination (record/header/separator/content) — "
                  "unresolved lines block the migration",
    }


def check_store_shape(store_doc: dict) -> list:
    """Old-tool refusal semantics on the store as DATA (旧工具对新格式
    明确拒绝): wrong format/schema must be REPORTED, never misread."""
    issues = []
    if not isinstance(store_doc, dict):
        issues.append("store root is not a JSON object")
        return issues
    if store_doc.get("format") != "decision-store":
        issues.append(f"store format {store_doc.get('format')!r} is not "
                      f"'decision-store' — refusing to interpret")
    version = store_doc.get("schema_version")
    if version != 1:
        issues.append(f"store schema_version {version!r} outside the "
                      f"known window [1, 1] — a newer store is refused, "
                      f"never guessed")
    return issues


# ── commands ────────────────────────────────────────────────────────────────


def cmd_sample(args) -> int:
    gov_dir = Path(args.gov_dir)
    migration_root = Path(args.migration_root)
    manifest_path = migration_root / args.migration_id / "input-manifest.json"
    if manifest_path.is_file():
        print(json.dumps({
            "verdict": "FAIL",
            "detail": f"{manifest_path} already exists — the origin "
                      f"manifest is retained and never overwritten; "
                      f"re-sampling produces a NEW migration id (ARCH-03)",
        }, ensure_ascii=False, indent=2))
        return 1
    md_path = gov_dir / MD_FILE_NAME
    if not md_path.is_file():
        print(json.dumps({
            "verdict": "FAIL",
            "detail": f"{md_path} does not exist",
        }, ensure_ascii=False, indent=2))
        return 1
    md_bytes = md_path.read_bytes()
    _, archive_files, archive_issues = _decision_archive(gov_dir)
    if archive_issues:
        print(json.dumps({"verdict": "FAIL", "archive_issues": archive_issues}, ensure_ascii=False))
        return 1
    manifest = {
        "migration_id": args.migration_id,
        "produced_by": "decision_migration_verify.sample",
        "produced_at": datetime.now().replace(microsecond=0).isoformat(),
        "files": {MD_FILE_NAME: _snapshot_entry(md_bytes), **archive_files},
        "environment": environment_report(gov_dir.parent),
        "note": "独立只读步骤产物 — 切换程序不得覆盖本文件 (ARCH-03)",
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(
        (json.dumps(manifest, ensure_ascii=False, indent=2)
         + "\n").encode("utf-8"))
    print(json.dumps({
        "verdict": "PASS",
        "manifest_path": str(manifest_path),
        "md_sha256": manifest["files"][MD_FILE_NAME]["sha256"],
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_verify(args) -> int:
    gov_dir = Path(args.gov_dir)
    migration_root = Path(args.migration_root)
    migration_dir = migration_root / args.migration_id
    issues = []
    manifest_path = migration_dir / "input-manifest.json"
    manifest_digest = None
    manifest = None
    if manifest_path.is_file():
        manifest = _read_json_or_fail(manifest_path, issues,
                                      "origin manifest")
        manifest_digest = hashlib.sha256(
            manifest_path.read_bytes()).hexdigest()
    else:
        issues.append(
            f"origin manifest missing: {manifest_path} — produce it with "
            f"the independent sampler (the controller never writes it)")
    report = {
        "tool": "decision_migration_verify",
        "migration_id": args.migration_id,
        "manifest_digest": manifest_digest,
        "generated_at": datetime.now().replace(
            microsecond=0).isoformat(),
        "environment": environment_report(gov_dir.parent),
        "input_snapshot_identity": None,
        "origin_manifest": None,
        "tool_and_dependency_identity": None,
        "normalization_rules": {
            "cells": "verbatim (split by the mirrored pre-cutover "
                     "code-span splitter; no whitespace/case/punctuation "
                     "normalization)",
            "row_raw": "verbatim line replay (byte-faithful projection "
                       "and rollback)",
            "lossy_normalization": "forbidden — any content change is a "
                                   "conversion failure",
        },
        "line_coverage_report": None,
        "per_id_field_diffs": None,
        "ops_reconciliation": None,
        "shadow_digest": None,
        "lock_dispositions": _verified_lock_dispositions(gov_dir, args.migration_id, issues),
        "independence_declaration": None,
    }
    env_issues = _env_gate(report["environment"])
    issues.extend(env_issues)

    shadow_path = migration_dir / "shadow" / STORE_FILE_NAME
    shadow_doc = None
    if shadow_path.is_file():
        try:
            shadow_bytes = shadow_path.read_bytes()
            shadow_doc = json.loads(shadow_bytes.decode("utf-8"))
            if not isinstance(shadow_doc, dict):
                issues.append("shadow store root is not a JSON object")
            report["shadow_digest"] = hashlib.sha256(shadow_bytes).hexdigest()
        except (OSError, ValueError) as exc:
            issues.append(f"shadow store unreadable: {exc}")
    else:
        issues.append(f"shadow store missing: {shadow_path}")

    md_path = gov_dir / MD_FILE_NAME
    if md_path.is_file():
        md_text = md_path.read_bytes().decode("utf-8")
        md_items = classify_lines_legacy(md_text)
        archive = _decision_archive(gov_dir)
        coverage = check_coverage(md_items)
        report["line_coverage_report"] = coverage
        if coverage["verdict"] == "FAIL":
            issues.append("coverage gate FAILED (unresolved lines block)")
        if manifest is not None:
            class_a = check_input_integrity(gov_dir, manifest,
                                            args.migration_id, archive)
            report["input_snapshot_identity"] = class_a
            report["origin_manifest"] = {
                "path": str(migration_dir / "input-manifest.json"),
                "produced_by": manifest.get("produced_by"),
                "produced_at": manifest.get("produced_at"),
            }
            if class_a["verdict"] == "FAIL":
                issues.append("input-integrity gate FAILED: "
                              + str(class_a.get("detail")))
        if shadow_doc is not None:
            shape_issues = check_store_shape(shadow_doc)
            issues.extend(shape_issues)
            if not shape_issues:
                class_b = check_logical_equivalence(md_items, shadow_doc)
                report["per_id_field_diffs"] = class_b
                if class_b["verdict"] == "FAIL":
                    issues.append("equivalence gate FAILED: "
                                  + str(class_b.get("detail")))
        class_c = check_ops_integrity(gov_dir, md_items, archive)
        report["ops_reconciliation"] = class_c
        if class_c["verdict"] == "FAIL":
            issues.append("ops-integrity gate FAILED: "
                          + str(class_c.get("detail")))
    else:
        issues.append(f"{md_path} does not exist")

    report["tool_and_dependency_identity"] = {
        "verifier_script": str(Path(__file__).resolve()),
        "verifier_script_sha256": report["environment"][
            "verifier_script_sha256"],
        "git_commit_digest": report["environment"]["git_commit_digest"],
        "parser_mirror_provenance": "verbatim semantic mirror of the "
                                    "pre-cutover writer splitter + "
                                    "engine row-anchored ID scan",
    }
    report["independence_declaration"] = {
        "rule_1_old_parser_adjudication": True,
        "rule_1_evidence": "all equivalence/coverage verdicts above are "
                           "produced ONLY by the mirrored legacy parser "
                           "in this file; no new-implementation parser is "
                           "consumed",
        "rule_2_precutover_validator": True,
        "rule_2_evidence": "this script is self-contained (stdlib only) "
                           "and runs as a controller subprocess; the "
                           "environment gate rejects a verdict produced "
                           "with the new modules importable",
        "shared_dependencies": [
            "stdlib only (no third-party packages)",
            "the mirrored legacy parser semantics (deliberately "
            "duplicated from the pre-cutover implementation — the "
            "duplication IS the independence)",
        ],
        "residual_risks": [
            "staged delivery: the REAL authority cutover is executed by a "
            "later authorized ticket (arch 实施顺序第 6 步 — this pack "
            "supports rehearsal, not activation of a production world "
            "without Coordinator authorization)",
            "the engine (verify_workflow.py) still reads the md "
            "projection face; JSON-era wiring of the freshness gate into "
            "the publish face is a cutover-ticket obligation",
            "decision archive writes are deferred outside MD_ACTIVE; "
            "any production cutover must explicitly approve its frozen window "
            "and a supported write route or operational recovery plan",
        ],
        "declaration": "independent BY STRUCTURE (separate process, "
                       "separate parser, forbidden-import gate) with the "
                       "shared dependencies and residual risks above — "
                       "not a bare '独立：是'",
    }
    report["issues"] = issues
    report["verdict"] = "PASS" if not issues else "FAIL"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


def cmd_reverse_check(args) -> int:
    gov_dir = Path(args.gov_dir)
    migration_dir = Path(args.migration_root) / args.migration_id
    export_path = migration_dir / "rollback-export.md"
    store_path = gov_dir / STORE_FILE_NAME
    backend = "json"
    issues = []
    epoch = None
    frozen_digest = None
    if args.require_frozen:
        authority = _read_json_or_fail(gov_dir / ".decision-store-state.json", issues, "rollback authority")
        if isinstance(authority, dict):
            frozen = authority.get("frozen")
            epoch = authority.get("epoch")
            frozen_digest = frozen.get("frozen_store_digest") if isinstance(frozen, dict) else None
            if (authority.get("state") != "ROLLBACK_FROZEN" or authority.get("backend") != "json"
                    or authority.get("migration_id") != args.migration_id
                    or type(epoch) is not int or epoch < 0 or not isinstance(frozen_digest, str)):
                issues.append("reverse check requires the current frozen JSON authority for this migration")
        elif not issues:
            issues.append("rollback authority is not a JSON object")
        issues.extend(_env_gate(environment_report(gov_dir.parent)))
    elif not store_path.is_file():
        # Standalone shadow replay is diagnostic and cannot activate a rollback.
        store_path = migration_dir / "shadow" / STORE_FILE_NAME
        backend = "shadow"

    result = {
        "tool": "decision_migration_verify.reverse-check",
        "migration_id": args.migration_id,
        "rollback_epoch": epoch,
        "store_backend": backend,
        "export_path": str(export_path),
        "store_source": str(store_path),
        "export_digest": None,
        "store_digest": None,
        "equivalence": None,
        "issues": issues,
    }
    if not issues:
        try:
            export_raw = export_path.read_bytes()
            store_raw = store_path.read_bytes()
            export_text = export_raw.decode("utf-8")
            store_doc = json.loads(store_raw.decode("utf-8"))
            result["export_digest"] = hashlib.sha256(export_raw).hexdigest()
            result["store_digest"] = hashlib.sha256(store_raw).hexdigest()
        except (OSError, ValueError) as exc:
            issues.append(f"rollback input unreadable: {exc}")
        else:
            if args.require_frozen and result["store_digest"] != frozen_digest:
                issues.append("rollback JSON bytes differ from the frozen store digest")
            shape_issues = check_store_shape(store_doc)
            issues.extend(shape_issues)
            if not shape_issues:
                result["equivalence"] = check_logical_equivalence(
                    classify_lines_legacy(export_text), store_doc)
                if result["equivalence"]["verdict"] != "PASS":
                    issues.append("rollback export does not represent the verified JSON store")
    result["verdict"] = "FAIL" if issues else "PASS"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] == "PASS" else 1


# ── negative injection suite (ARCH-04 负向验收) ─────────────────────────────


def _base_md() -> str:
    return (
        "# 当前项目决策记录\n\n"
        "| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 "
        "| 影响范围 | 决策人 | 关联任务 | 后续动作 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- "
        "| --- |\n"
        "| DEC-001 | 2026-09-25 | t1 | b1 | c1 | a1 | r1 | s1 | "
        "Coordinator | FIX-1 | x1 |\n"
        "| DEC-002 | 2026-09-25 | t2 | b2 | c2 （机器写入：governance-store "
        "decision-append op-abc；schema v1） | | | | | | |\n"
        "| DEC-003 | 2026-09-26 | t3 | b3 | c3 | | | | | | |\n")


def _shadow_from(md_text: str) -> dict:
    items = classify_lines_legacy(md_text)
    records = []
    for item in items:
        if item["kind"] == "record":
            records.append({
                "id": item["id"], "shape": ("live5" if len(item["cells"])
                                            == 5 else
                                           ("legacy11" if len(
                                               item["cells"]) == 11
                                            else "variant")),
                "cells": item["cells"], "row_raw": item["row_raw"],
                "source_line": item["line_no"], "provenance": None,
            })
    return {
        "format": "decision-store", "schema_version": 1,
        "records": records,
        "items": [{key: i[key] for key in ("kind", "id", "parent_id", "text") if key in i}
                  for i in items],
    }


def cmd_negative_suite(args) -> int:
    """Seven injected faults; each MUST be rejected by its named gate.
    A case that PASSES its gate is a verdict FAIL (the gate is broken)."""
    results = []
    tmp = Path(tempfile.mkdtemp(prefix="feat061-negative-"))

    def run_gate(name, *, md_text, shadow, ledger=None):
        """Run the verifier gates against an injected world."""
        case_dir = tmp / name
        gov = case_dir / ".governance"
        gov.mkdir(parents=True, exist_ok=True)
        (gov / MD_FILE_NAME).write_bytes(md_text.encode("utf-8"))
        if ledger is not None:
            (gov / OPS_LEDGER_NAME).write_bytes(
                json.dumps(ledger, ensure_ascii=False).encode("utf-8"))
        issues = []
        items = classify_lines_legacy(md_text)
        coverage = check_coverage(items)
        if coverage["verdict"] == "FAIL":
            issues.append("coverage")
        if shadow is not None:
            for issue in check_store_shape(shadow):
                issues.append("store-shape")
                break
            equivalence = check_logical_equivalence(items, shadow)
            if equivalence["verdict"] == "FAIL":
                issues.append("equivalence")
        if ledger is not None:
            class_c = check_ops_integrity(gov, items)
            if class_c["verdict"] == "FAIL":
                issues.append("ops-integrity")
        return issues

    # ① delete-row: one record vanishes between md and shadow.
    issues = run_gate(
        "delete-row", md_text=_base_md(),
        shadow=_shadow_from(_base_md().replace(
            "| DEC-002 | 2026-09-25 | t2 | b2 | c2 （机器写入：governance-store "
            "decision-append op-abc；schema v1） | | | | | | |\n", "")))
    results.append({"case": "①删行", "gate": "equivalence",
                    "rejected": bool(issues)})

    # ② duplicate-id: two shadow records share one id.
    shadow = _shadow_from(_base_md())
    shadow["records"].append(dict(shadow["records"][0]))
    issues = run_gate("duplicate-id", md_text=_base_md(), shadow=shadow)
    results.append({"case": "②重复ID", "gate": "equivalence(dup)",
                    "rejected": bool(issues)})

    # ③ field-change: a content cell silently differs (历史勘正混入).
    shadow = _shadow_from(_base_md())
    shadow["records"][0]["cells"][4] = "c1-被勘正"
    issues = run_gate("field-change", md_text=_base_md(), shadow=shadow)
    results.append({"case": "③字段变化", "gate": "equivalence",
                    "rejected": bool(issues)})

    # ④ dangling-ref: a committed op's marker is absent from the world.
    ledger = {"operations": {
        "op-ghost": {"command": "decision-append", "status": "ok",
                     "input_fingerprint": "x"},
    }}
    issues = run_gate("dangling-ref", md_text=_base_md(),
                      shadow=_shadow_from(_base_md()), ledger=ledger)
    results.append({"case": "④悬空引用(ops对账)", "gate": "ops-integrity",
                    "rejected": bool(issues)})

    # ⑤ unresolved-line: an unexplainable pipe row appears.
    issues = run_gate(
        "unresolved-line",
        md_text=_base_md() + "| 某手写行 | 没有DEC锚点 |\n",
        shadow=None)
    results.append({"case": "⑤未解析行", "gate": "coverage",
                    "rejected": bool(issues)})

    # ⑥ stale evidence: the manifest no longer describes the md world.
    case_dir = tmp / "stale-evidence"
    gov = case_dir / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / MD_FILE_NAME).write_bytes(_base_md().encode("utf-8"))
    stale_manifest = {
        "migration_id": "M-STALE",
        "produced_by": "decision_migration_verify.sample",
        "files": {MD_FILE_NAME: {"sha256": "0" * 64, "size_bytes": 1}},
    }
    class_a = check_input_integrity(gov, stale_manifest, "M-STALE")
    results.append({"case": "⑥陈旧证据(错误manifest)", "gate": "input-integrity",
                    "rejected": class_a["verdict"] == "FAIL"})

    # ⑦ load-new-helper: the forbidden-import gate must fire.
    saved = dict(sys.modules)
    try:
        sys.modules["decision_repository"] = type(sys)("decision_repository")
        report = environment_report(tmp)
        env_issues = _env_gate(report)
    finally:
        sys.modules.clear()
        sys.modules.update(saved)
    results.append({"case": "⑦加载新helper", "gate": "environment",
                    "rejected": bool(env_issues)})

    verdict = "PASS" if all(r["rejected"] for r in results) else "FAIL"
    payload = {
        "tool": "decision_migration_verify.negative-suite",
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "results": results,
        "fixture_root": str(tmp),
        "verdict": verdict,
        "detail": None if verdict == "PASS" else
                  "at least one injected fault was NOT rejected — the "
                  "corresponding gate is broken (ARCH-04 负向验收)",
    }
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes((json.dumps(payload, ensure_ascii=False, indent=2)
                         + "\n").encode("utf-8"))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 1


def cmd_environment(args) -> int:
    print(json.dumps(environment_report(Path(args.root or Path.cwd())),
                     ensure_ascii=False, indent=2))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="decision_migration_verify.py",
        description="FEAT-061 independent verifier (Layer 6) — self-"
                    "contained, stdlib-only, forbidden-import gated")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sample", help="produce the origin manifest")
    p.add_argument("--gov-dir", required=True)
    p.add_argument("--migration-id", required=True)
    p.add_argument("--migration-root", required=True)

    p = sub.add_parser("verify", help="three-class integrity proof")
    p.add_argument("--gov-dir", required=True)
    p.add_argument("--migration-id", required=True)
    p.add_argument("--migration-root", required=True)

    p = sub.add_parser("reverse-check", help="rollback representability")
    p.add_argument("--gov-dir", required=True)
    p.add_argument("--migration-id", required=True)
    p.add_argument("--migration-root", required=True)
    p.add_argument("--require-frozen", action="store_true",
                   help="bind proof to current frozen JSON authority; no shadow fallback")

    p = sub.add_parser("negative-suite", help="injected-fault gate proof")
    p.add_argument("--out", default=None)

    p = sub.add_parser("environment", help="environment report")
    p.add_argument("--root", default=None)
    return parser


def main(argv=None) -> int:
    try:
        # FIX-278 caliber: explicit UTF-8 stdio — a Windows console must
        # never re-decode the structured verdict as GBK.
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — best-effort console hygiene
        pass
    args = build_parser().parse_args(argv)
    handlers = {
        "sample": cmd_sample,
        "verify": cmd_verify,
        "reverse-check": cmd_reverse_check,
        "negative-suite": cmd_negative_suite,
        "environment": cmd_environment,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
