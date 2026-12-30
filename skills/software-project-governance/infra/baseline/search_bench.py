"""Controlled search benchmark (E4 / D0 item 2).

Locks the T3 15-question public set onto a frozen corpus snapshot plus a
per-file fingerprint manifest, runs the same multi-method matrix as T3 in
the default rollback-journal mode (the D0 threshold binding), and validates
a private isomorphic holdout set without running/tuning against it.

Corpus definition follows T3 exactly: four hot ledgers (plan-tracker.md,
evidence-log.md, decision-log.md, risk-log.md) + ``archive/**/*.md`` except
``archive/index.md`` and ``archive/.migration/``.

Run:
    python .../baseline/search_bench.py prepare \
        --project-root <repo> --material-dir <dir> \
        --source-queries <path to T3 queries.json>
    python .../baseline/search_bench.py run \
        --corpus-dir <frozen-corpus> --queries <public-queries.json> \
        --out <search-benchmark-public.json> [--current-entry]
    python .../baseline/search_bench.py check-holdout \
        --corpus-dir <frozen-corpus> --holdout <holdout-queries.json> \
        --out <holdout-meta.json>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    decode_output,
    ensure_console_utf8,
    file_fingerprint,
    read_json,
    read_text,
    run_capture,
    sha256_bytes,
    sha256_file,
    sha256_text,
    write_json,
)

SCRIPT_VERSION = PROBE_VERSIONS["search_bench"]
QUERY_SCHEMA = "search-bench-queries/1"
BENCH_SCHEMA = "search-bench/1"
CORPUS_MANIFEST_SCHEMA = "corpus-manifest/1"

ID_PAT = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?$")
ID_HEAD = re.compile(r"^([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+)\s*[:：]")
PRI_CELLS = {"P0", "P1", "P2", "P3"}
CJK_PAT = re.compile(r"[\u3400-\u9fff]+")

HOT_FILES = ("plan-tracker.md", "evidence-log.md", "decision-log.md",
             "risk-log.md")
HOT_FAMILIES = {
    "plan-tracker.md": "plan",
    "evidence-log.md": "evidence",
    "decision-log.md": "decision",
    "risk-log.md": "risk",
}
SKIP_LITERAL_NAMES = {"index.md"}

FAMILY_SETS = {
    "evidence": ("evidence", "archive-evidence"),
    "decision": ("decision", "archive-decisions"),
    "plan": ("plan", "archive-tasks"),
    "risk": ("risk", "archive-risks"),
}

# SQLite FTS5 is required for the u61/tri/big index variants (reference host
# Python 3.14.3 / SQLite 3.50.4 has FTS5); builds without FTS5 cannot run the
# benchmark. See README environment note.
METHODS = ("u61", "u61-or", "tri", "tri-or", "big", "big-or", "literal")
SEARCH_CATEGORIES = ("literal", "rewrite", "paraphrase")
# Frozen 0.103.5 baseline public set composition (15 questions); reuse on a
# different public set requires updating these expectations together.
PUBLIC_CATEGORY_COUNTS = {
    "id": 4, "literal": 2, "trace": 1, "paraphrase": 1, "rewrite": 6,
    "absent": 1,
}
PUBLIC_SOURCE_FAMILY_COUNTS = {
    "none": 6, "decision": 3, "evidence": 5, "plan": 1,
}
# Record id tokens (DEC-/, RISK-/, FEAT-/, EVD-/, FIX-/ ...) are forbidden in
# rewrite/paraphrase stems so the holdout cannot be hit by a literal id.
RECORD_ID_IN_TEXT_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:Q|[A-Z][A-Z0-9]{1,})-[0-9]+(?![A-Za-z0-9])")


def corpus_files(corpus_dir):
    """Return corpus files as posix relative paths (T3 scope)."""
    hot = [name for name in HOT_FILES
           if os.path.isfile(os.path.join(corpus_dir, name))]
    arch = []
    archive_root = os.path.join(corpus_dir, "archive")
    if os.path.isdir(archive_root):
        for dirpath, dirnames, filenames in os.walk(archive_root):
            dirnames[:] = sorted(d for d in dirnames if d != ".migration")
            if ".migration" in dirpath.split(os.sep):
                continue
            for name in sorted(filenames):
                if name.endswith(".md") and name not in SKIP_LITERAL_NAMES:
                    rel = os.path.relpath(os.path.join(dirpath, name),
                                          corpus_dir)
                    arch.append(rel.replace("\\", "/"))
    return hot + sorted(arch)


def family_of(relpath):
    base = os.path.basename(relpath)
    if base in HOT_FAMILIES:
        return HOT_FAMILIES[base]
    parts = relpath.replace("\\", "/").split("/")
    if len(parts) >= 2 and parts[0] == "archive":
        return "archive-" + parts[1]
    return "other"


def parse_id(cells):
    c0 = cells[0].strip().lstrip(">").strip() if cells else ""
    match = ID_PAT.match(c0)
    if match:
        return match.group(0)
    if c0 in PRI_CELLS and len(cells) > 1:
        match = ID_PAT.match(cells[1].strip())
        if match:
            return match.group(0)
    return None


def parse_unit(cells):
    # T3 only scanned cells 1:3 for units; keep that exact behavior.
    for cell in cells[1:3]:
        value = cell.strip()
        if ID_PAT.match(value):
            return value
    return None


def parse_rows(corpus_dir):
    """Parse rows with the T3 rules (physical lines; table/heading rows)."""
    rows = []
    sources = []
    for rel in corpus_files(corpus_dir):
        path = os.path.join(corpus_dir, rel)
        with open(path, "rb") as handle:
            raw = handle.read()
        fsha = sha256_bytes(raw)
        sources.append({"path": rel, "bytes": len(raw), "sha256": fsha})
        text = raw.decode("utf-8", "replace")
        family = family_of(rel)
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            rid = None
            unit = None
            is_row = False
            core = stripped.lstrip(">").strip()
            if core.startswith("|"):
                cells = [cell.strip() for cell in core.strip("|").split("|")]
                rid = parse_id(cells)
                unit = parse_unit(cells)
                is_row = rid is not None or len(cells) >= 3
            elif stripped.startswith("## "):
                match = ID_HEAD.match(stripped[3:])
                if match:
                    rid = match.group(1)
                    is_row = True
            if not is_row:
                continue
            rows.append({
                "id": rid,
                "family": family,
                "unit": unit,
                "src": rel,
                "line_no": line_no,
                "sha256": sha256_text(line),
                "brief": core[:60],
                "text": line,
            })
    return rows, sources


def build_corpus_manifest(corpus_dir, freeze_dir=None):
    """Per-file fingerprint manifest; optionally copy a frozen snapshot."""
    entries = []
    total_bytes = 0
    total_lines = 0
    frozen_verified = True
    for rel in corpus_files(corpus_dir):
        src = os.path.join(corpus_dir, rel)
        fp = file_fingerprint(src)
        entries.append({
            "path": rel,
            "bytes": fp["bytes"],
            "lines": fp["lines"],
            "sha256": fp["sha256"],
        })
        total_bytes += fp["bytes"]
        total_lines += fp["lines"]
        if freeze_dir:
            dst = os.path.join(freeze_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            if sha256_file(dst) != fp["sha256"]:
                frozen_verified = False
    rows, _sources = parse_rows(freeze_dir or corpus_dir)
    canonical = json.dumps(
        entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "schema": CORPUS_MANIFEST_SCHEMA,
        "script_version": SCRIPT_VERSION,
        "corpus_root": os.path.abspath(corpus_dir),
        "frozen_root": os.path.abspath(freeze_dir) if freeze_dir else None,
        "scope": (
            "four hot ledgers + archive/**/*.md excluding archive/index.md "
            "and archive/.migration/ (T3 scope)"),
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "total_lines": total_lines,
        "row_count": len(rows),
        "id_row_count": sum(1 for row in rows if row["id"]),
        "entries": entries,
        "manifest_sha256": sha256_text(canonical),
        "frozen_verified": frozen_verified if freeze_dir else None,
    }


def normalize_queries(source_payload, source_path=None):
    """Normalize T3's nine + new into the controlled public query schema."""
    items = list(source_payload.get("nine") or []) + list(
        source_payload.get("new") or [])
    questions = []
    for item in items:
        number = item.get("no")
        source_kind = item.get("kind")
        target_ids = list(item.get("target_ids") or [])
        if number == "q8" or (source_kind == "lookup" and not target_ids):
            category = "absent"
        elif number == "q9":
            category = "paraphrase"
        elif str(number).startswith("n"):
            category = "rewrite"
        elif source_kind == "lookup":
            category = "id"
        elif source_kind == "trace":
            category = "trace"
        elif source_kind == "search":
            category = "literal"
        else:
            category = "other"
        questions.append({
            "no": number,
            "category": category,
            "source_kind": source_kind,
            "source_family": item.get("family"),
            "q": item.get("q"),
            "target_ids": target_ids,
            "expected": list(item.get("expected") or []),
            "unit": item.get("unit"),
            "source_note": item.get("note"),
            "changes_vs_source": [],
        })
    payload = {
        "schema": QUERY_SCHEMA,
        "set": "public",
        "script_version": SCRIPT_VERSION,
        "source": {
            "path": os.path.abspath(source_path) if source_path else None,
            "sha256": (sha256_file(source_path)
                       if source_path and os.path.isfile(source_path)
                       else sha256_text(json.dumps(
                           source_payload, ensure_ascii=False,
                           sort_keys=True))),
        },
        "source_meta": source_payload.get("meta"),
        "questions": questions,
    }
    return payload


def verify_queries_ground_truth(questions, rows, accept_updates=False):
    """Exact-ID lookup ground-truth check; never uses search results.

    ``accept_updates=True`` is used only when preparing the controlled
    public set: expected locations moved by archival are updated and
    recorded in ``changes_vs_source``. Holdout validation and benchmark
    runs use the default (stale expectations are a failure).
    """
    by_id = {}
    for row in rows:
        if row["id"]:
            by_id.setdefault(row["id"], set()).add(row["src"])
    report = []
    ok_all = True
    updated = []
    for question in questions:
        item = dict(question)
        category = item["category"]
        lookup_ids = (item["target_ids"][1:]
                      if category == "trace" else item["target_ids"])
        actual = sorted({(src, target_id)
                         for target_id in lookup_ids
                         for src in by_id.get(target_id, set())})
        previous = sorted({(entry["src"], entry["id"])
                           for entry in item.get("expected") or []})
        missing_ids = [target_id for target_id in item.get("target_ids") or []
                       if target_id not in by_id]
        matches = actual == previous
        ok = (matches or accept_updates) and not missing_ids
        changes = []
        if actual != previous:
            changes.append({
                "type": "expected_locations_updated_by_exact_id_lookup",
                "previous": [{"src": src, "id": tid}
                             for src, tid in previous],
                "current": [{"src": src, "id": tid}
                            for src, tid in actual],
            })
        if missing_ids:
            changes.append({"type": "target_id_missing", "ids": missing_ids})
        if changes:
            item["changes_vs_source"] = list(
                item.get("changes_vs_source") or []) + changes
        item["expected"] = [{"src": src, "id": tid}
                            for src, tid in actual]
        item["ground_truth_check"] = {
            "exact_id_lookup_matches": matches,
            "missing_target_ids": missing_ids,
            "row_locations": {
                target_id: len(by_id.get(target_id, set()))
                for target_id in item.get("target_ids") or []
                if target_id
            },
        }
        updated.append(item)
        report.append({
            "no": item["no"],
            "category": category,
            "target_ids": item.get("target_ids") or [],
            "expected_sources": [{"src": src, "id": tid}
                                 for src, tid in actual],
            "ok": ok,
            "changes": changes,
            "missing_target_ids": missing_ids,
        })
        ok_all = ok_all and ok
    return updated, {"ok": ok_all, "accept_updates": accept_updates,
                     "questions": report}


# ---------------------------------------------------------------------------
# Index build + query execution (T3 mechanics, parameterized journal mode)
# ---------------------------------------------------------------------------

def bigram_text(text):
    def repl(match):
        run = match.group(0)
        if len(run) < 2:
            return run
        return " ".join(run[i:i + 2] for i in range(len(run) - 1))
    return CJK_PAT.sub(repl, text)


def esc(text):
    return text.replace('"', '""')


def payload_bytes(hits, brief_len=60):
    if not hits:
        return 0
    data = json.dumps([
        {"id": hit[0], "family": hit[1], "src": hit[2], "line": hit[3],
         "sha256": hit[4], "brief": hit[5][:brief_len]}
        for hit in hits
    ], ensure_ascii=False)
    return len(data.encode("utf-8"))


def build_variant(rows, variant, db_path, source_files,
                  journal_mode="default"):
    if os.path.exists(db_path):
        os.remove(db_path)
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.exists(db_path + suffix):
            os.remove(db_path + suffix)
    started = time.perf_counter()
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    if journal_mode == "wal":
        cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("""CREATE TABLE records(
        rid INTEGER PRIMARY KEY, id TEXT, family TEXT, unit TEXT, src TEXT,
        line_no INTEGER, sha256 TEXT, brief TEXT, text TEXT)""")
    cur.execute("CREATE TABLE relations(src_id TEXT, rel TEXT, dst_id TEXT)")
    cur.execute("CREATE INDEX ix_records_id ON records(id)")
    cur.execute("CREATE INDEX ix_records_unit ON records(unit)")
    if variant == "u61":
        cur.execute("CREATE VIRTUAL TABLE fts USING fts5(text, rid UNINDEXED)")
        transform = lambda t: t  # noqa: E731
    elif variant == "tri":
        cur.execute(
            "CREATE VIRTUAL TABLE fts USING fts5(text, rid UNINDEXED, "
            "tokenize='trigram')")
        transform = lambda t: t  # noqa: E731
    else:
        cur.execute("CREATE VIRTUAL TABLE fts USING fts5(text, rid UNINDEXED)")
        transform = bigram_text
    cur.executemany(
        "INSERT INTO records(id,family,unit,src,line_no,sha256,brief,text) "
        "VALUES(?,?,?,?,?,?,?,?)",
        [(row["id"], row["family"], row["unit"], row["src"], row["line_no"],
          row["sha256"], row["brief"], row["text"]) for row in rows])
    cur.executemany(
        "INSERT INTO fts(text,rid) VALUES(?,?)",
        [(transform(row["text"]), index + 1)
         for index, row in enumerate(rows)])
    relations = extract_relations(rows)
    cur.executemany("INSERT INTO relations VALUES(?,?,?)", relations)
    cur.execute(
        "CREATE TABLE source_files(path TEXT PRIMARY KEY, bytes INTEGER, "
        "sha256 TEXT)")
    cur.executemany(
        "INSERT INTO source_files VALUES(?,?,?)",
        [(entry["path"], entry["bytes"], entry["sha256"])
         for entry in source_files])
    observed_mode = cur.execute("PRAGMA journal_mode").fetchone()[0]
    con.commit()
    con.close()
    elapsed = time.perf_counter() - started
    db_bytes = os.path.getsize(db_path)
    source_bytes = sum(entry["bytes"] for entry in source_files)
    result = {
        "db": os.path.basename(db_path),
        "build_seconds": round(elapsed, 4),
        "db_bytes": db_bytes,
        "db_over_source": (round(db_bytes / source_bytes, 3)
                           if source_bytes else None),
        "relations": len(relations),
        "journal_mode": observed_mode,
        "wal_file_present": os.path.exists(db_path + "-wal"),
    }
    return result


def extract_relations(rows):
    relations = []
    pattern = re.compile(r"refs\[(\w+):([A-Za-z0-9_.\-]+)=[^\]]*\]")
    for row in rows:
        if not row["id"]:
            continue
        for match in pattern.finditer(row["text"]):
            kind, target = match.group(1), match.group(2)
            if kind in ("governance_id", "evidence"):
                relations.append((row["id"], "refs", target))
    return relations


def run_search(db_path, method, query, family, k=5):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    families = FAMILY_SETS.get(family, (family,)) if family else None
    if families:
        family_sql = " AND r.family IN (%s)" % ",".join("?" * len(families))
        family_params = list(families)
    else:
        family_sql = ""
        family_params = []
    started = time.perf_counter()
    fallback = False
    if method == "literal" or (method == "tri" and len(query) < 3):
        fallback = method == "tri"
        sql = ("SELECT r.id,r.family,r.src,r.line_no,r.sha256,r.brief "
               "FROM records r WHERE r.text LIKE ?%s LIMIT ?" % family_sql)
        rows = cur.execute(
            sql, tuple(["%%%s%%" % query] + family_params + [k])).fetchall()
    else:
        if method == "tri":
            match_expr = '"%s"' % esc(query)
        elif method == "tri-or":
            runs = [esc(token) for token in re.findall(
                r"[\u3400-\u9fff]{3,}|[A-Za-z0-9_]{3,}", query)]
            if not runs:
                fallback = True
                sql = ("SELECT r.id,r.family,r.src,r.line_no,r.sha256,"
                       "r.brief FROM records r WHERE r.text LIKE ?%s "
                       "LIMIT ?" % family_sql)
                rows = cur.execute(
                    sql, tuple(["%%%s%%" % query] + family_params
                               + [k])).fetchall()
                elapsed = time.perf_counter() - started
                con.close()
                return rows, elapsed, fallback
            match_expr = " OR ".join('"%s"' % token for token in runs)
        elif method in ("u61", "big"):
            source = query if method == "u61" else bigram_text(query)
            terms = [esc(token) for token in re.findall(
                r"\w+|[\u3400-\u9fff]+", source)]
            match_expr = " ".join('"%s"' % token for token in terms)
        else:  # u61-or / big-or
            if method == "u61-or":
                terms = [esc(token) for token in re.findall(
                    r"[\u3400-\u9fff]{2,}|\w+", query)]
            else:
                terms = [esc(token) for token in
                         bigram_text(query).split()]
            match_expr = " OR ".join(
                '"%s"' % token if " " not in token else token
                for token in terms)
        sql = ("SELECT r.id,r.family,r.src,r.line_no,r.sha256,r.brief "
               "FROM fts f JOIN records r ON r.rid=f.rid "
               "WHERE fts MATCH ?%s ORDER BY rank LIMIT ?" % family_sql)
        rows = cur.execute(
            sql, tuple([match_expr] + family_params + [k])).fetchall()
    elapsed = time.perf_counter() - started
    con.close()
    return rows, elapsed, fallback


def run_trace(db_path, unit, k=5):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    started = time.perf_counter()
    evidence_rows = cur.execute(
        "SELECT id,src,line_no,sha256,brief FROM records WHERE unit=? AND "
        "family='evidence' AND id LIKE 'EVD-%' AND "
        "text LIKE '%refs[governance_id:%' ORDER BY rid LIMIT ?",
        (unit, k)).fetchall()
    path = []
    if evidence_rows:
        first = evidence_rows[0]
        destinations = cur.execute(
            "SELECT dst_id FROM relations WHERE src_id=? AND rel='refs'",
            (first[0],)).fetchall()
        path.append({"id": first[0], "src": first[1], "line": first[2]})
        for (dest,) in destinations:
            rows = cur.execute(
                "SELECT id,src,line_no,sha256,brief FROM records WHERE "
                "id=? AND family IN ('decision','archive-decisions') "
                "LIMIT 1", (dest,)).fetchall()
            for row in rows:
                path.append({"id": row[0], "src": row[1], "line": row[2]})
    elapsed = time.perf_counter() - started
    con.close()
    return path, elapsed


def _sum_by_category(results, method, key, category):
    items = [item["methods"][method][key]
             for item in results if item.get("category") == category
             and method in (item.get("methods") or {})]
    return {"hits": sum(1 for value in items if value), "total": len(items)}


def run_benchmark(rows, source_files, questions, work_dir=None,
                  journal_mode="default"):
    """Build the three index variants and execute the full query matrix."""
    updated_questions, gt_report = verify_queries_ground_truth(questions, rows)
    if not gt_report["ok"]:
        raise ValueError(
            "ground truth verification failed before benchmark run")
    owned_tmp = None
    if work_dir is None:
        owned_tmp = tempfile.TemporaryDirectory(prefix="d0-search-bench-")
        work_dir = owned_tmp.name
    os.makedirs(work_dir, exist_ok=True)
    dbs = {}
    variants = {}
    try:
        for variant in ("u61", "tri", "big"):
            db_path = os.path.join(work_dir, "t3-%s.db" % variant)
            variants[variant] = build_variant(
                rows, variant, db_path, source_files,
                journal_mode=journal_mode)
            variants[variant]["db_path"] = db_path
            dbs[variant] = db_path
        results = []
        for question in updated_questions:
            category = question["category"]
            targets = set(question["target_ids"])
            item = {
                "no": question["no"],
                "category": category,
                "q": question["q"],
                "target_ids": question["target_ids"],
            }
            if category == "trace":
                path, elapsed = run_trace(dbs["u61"], question["q"])
                path_ids = [entry["id"] for entry in path]
                item["trace"] = {
                    "path": path,
                    "seconds": round(elapsed, 5),
                    "top1_ok": bool(path) and path[0]["id"] in targets,
                    "full_ok": path_ids == question["target_ids"][1:],
                }
            elif category in ("id", "absent"):
                con = sqlite3.connect(dbs["u61"])
                started = time.perf_counter()
                hits = con.execute(
                    "SELECT id,family,src,line_no,sha256,brief FROM records "
                    "WHERE id=? LIMIT 5", (question["q"],)).fetchall()
                elapsed = time.perf_counter() - started
                con.close()
                got = sorted({(row[2], row[0]) for row in hits})
                expected = sorted({
                    (entry["src"], entry["id"])
                    for entry in question.get("expected") or []})
                item["id"] = {
                    "hits": [{"id": row[0], "src": row[2], "line": row[3]}
                             for row in hits],
                    "seconds": round(elapsed, 6),
                    "exact_match": got == expected,
                    "top1_ok": bool(hits) and hits[0][0] in targets
                    if category == "id" else not hits,
                    "empty_ok": not hits,
                    "bytes_top1": payload_bytes(hits[:1]),
                    "bytes_top5": payload_bytes(hits),
                }
            else:
                method_results = {}
                for name in METHODS:
                    db = dbs["u61"] if name in (
                        "u61", "u61-or", "literal") else (
                        dbs["tri"] if name.startswith("tri") else dbs["big"])
                    hits, elapsed, fallback = run_search(
                        db, name, question["q"],
                        question.get("source_family"))
                    top1 = hits[0] if hits else None
                    top1_ok = bool(top1) and top1[0] in targets
                    top5_found = len({row[0] for row in hits
                                      if row[0] in targets})
                    method_results[name] = {
                        "top1_id": top1[0] if top1 else None,
                        "top1_src": top1[2] if top1 else None,
                        "top1_ok": top1_ok,
                        "top5_targets_found": top5_found,
                        "top5_hit": top5_found > 0,
                        "seconds": round(elapsed, 6),
                        "fallback_used": fallback,
                        "bytes_top1": payload_bytes(hits[:1]),
                        "bytes_top5": payload_bytes(hits),
                        "top5_ids": [row[0] for row in hits],
                    }
                item["methods"] = method_results
            results.append(item)

        summary = {"by_method": {}}
        for method in METHODS:
            entry = {
                "literal_top1": _sum_by_category(
                    results, method, "top1_ok", "literal"),
                "rewrite_top1": _sum_by_category(
                    results, method, "top1_ok", "rewrite"),
                "rewrite_top5": _sum_by_category(
                    results, method, "top5_hit", "rewrite"),
                "paraphrase_top1": _sum_by_category(
                    results, method, "top1_ok", "paraphrase"),
                "paraphrase_top5": _sum_by_category(
                    results, method, "top5_hit", "paraphrase"),
            }
            summary["by_method"][method] = entry
        id_rows = [item for item in results if item["category"] == "id"]
        absent_rows = [item for item in results
                       if item["category"] == "absent"]
        trace_rows = [item for item in results
                      if item["category"] == "trace"]
        summary["id_exact"] = {
            "hits": sum(1 for item in id_rows
                        if item["id"]["exact_match"]),
            "total": len(id_rows)}
        summary["trace"] = {
            "top1_hits": sum(1 for item in trace_rows
                             if item["trace"]["top1_ok"]),
            "full_hits": sum(1 for item in trace_rows
                             if item["trace"]["full_ok"]),
            "total": len(trace_rows)}
        summary["absent_empty"] = {
            "correct": sum(1 for item in absent_rows
                           if item["id"]["empty_ok"]),
            "total": len(absent_rows)}
        max_bytes_top5 = 0
        for item in results:
            if "methods" in item:
                for value in item["methods"].values():
                    max_bytes_top5 = max(
                        max_bytes_top5, value["bytes_top5"])
            elif "id" in item:
                max_bytes_top5 = max(
                    max_bytes_top5, item["id"]["bytes_top5"])
        summary["max_payload_bytes_top5"] = max_bytes_top5
        summary["notes"] = (
            "id lookup/trace use the ID/unit lookup path; literal, rewrite "
            "and paraphrase use the seven search methods. 'paraphrase' is "
            "the original q9 challenge; 'rewrite' is the six n1-n6 Chinese "
            "questions scored top5>=5/6 in T3.")
        return {
            "ground_truth": gt_report,
            "questions": updated_questions,
            "variants": {name: {
                key: value for key, value in payload.items()
                if key != "db_path"} for name, payload in variants.items()},
            "results": results,
            "summary": summary,
        }
    finally:
        if owned_tmp:
            owned_tmp.cleanup()


def run_current_entry_contrast(project_root, questions, timeout=120):
    """Contrast the existing loop materials entry (read-only)."""
    verify_path = os.path.join(
        project_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py")
    output = []
    for question in questions:
        unit = question.get("unit") or "DOC-030"
        argv = [sys.executable, verify_path, "loop", "materials",
                "--project-root", project_root, "--unit", unit,
                "--query", question["q"], "--json"]
        outcome = run_capture(argv, cwd=project_root, timeout=timeout)
        text = decode_output(outcome["stdout"])
        try:
            payload = json.loads(text)
        except ValueError:
            payload = {}
        items = payload.get("items") if isinstance(payload.get("items"),
                                                     list) else []
        items_json = json.dumps(items, ensure_ascii=False)
        targets = set(question.get("target_ids") or [])
        hit = bool(items) and any(target in items_json for target in targets)
        output.append({
            "no": question["no"],
            "unit": unit,
            "state": payload.get("state", "exit%d" % outcome["exit_code"]),
            "items": len(items),
            "bytes": outcome["stdout_bytes"],
            "seconds": round(outcome["duration_ms"] / 1000.0, 3),
            "target_hit": hit,
        })
    return {
        "entry": "verify_workflow.py loop materials --query (read-only)",
        "project_root": os.path.abspath(project_root),
        "hits": sum(1 for row in output if row["target_hit"]),
        "total": len(output),
        "questions": output,
    }


def _family_key(question):
    return question.get("source_family") or "none"


def _record_ids_in_text(text):
    return sorted(set(RECORD_ID_IN_TEXT_RE.findall(text or "")))


def validate_holdout_queries(questions, rows, public_counts=None,
                             public_source_family_counts=None):
    """Validate holdout isomorphism + ground truth + content-word rule.

    Isomorphism rules (frozen public set): category counts and overall
    source_family composition match the public set; rewrite/paraphrase stems
    must not contain record ids; declared source_family must match the target
    row family; unique source by ID and content-word overlap apply.
    """
    public_counts = public_counts or PUBLIC_CATEGORY_COUNTS
    public_source_family_counts = (
        public_source_family_counts or PUBLIC_SOURCE_FAMILY_COUNTS)
    counts = {}
    family_counts = {}
    for question in questions:
        counts[question["category"]] = counts.get(
            question["category"], 0) + 1
        key = _family_key(question)
        family_counts[key] = family_counts.get(key, 0) + 1
    errors = []
    total = len(questions)
    if total < 15:
        errors.append("holdout has %d questions; >=15 required" % total)
    if counts.get("rewrite", 0) < 6:
        errors.append("rewrite count %d < 6" % counts.get("rewrite", 0))
    if total == 15:
        for category, expected_count in public_counts.items():
            if counts.get(category, 0) != expected_count:
                errors.append(
                    "category %s count %d != public %d"
                    % (category, counts.get(category, 0), expected_count))
        for family, expected_count in public_source_family_counts.items():
            if family_counts.get(family, 0) != expected_count:
                errors.append(
                    "source_family %s count %d != public %d"
                    % (family, family_counts.get(family, 0), expected_count))
    else:
        for category, expected_count in public_counts.items():
            if counts.get(category, 0) < expected_count:
                errors.append(
                    "category %s count %d < public %d"
                    % (category, counts.get(category, 0), expected_count))
        for family, expected_count in public_source_family_counts.items():
            if family_counts.get(family, 0) < expected_count:
                errors.append(
                    "source_family %s count %d < public %d"
                    % (family, family_counts.get(family, 0), expected_count))
    record_id_free_ok = True
    for question in questions:
        if question.get("category") in ("rewrite", "paraphrase"):
            found_ids = _record_ids_in_text(question.get("q"))
            if found_ids:
                record_id_free_ok = False
                errors.append(
                    "%s rewrite/paraphrase question stem contains record "
                    "ID(s): %s" % (question.get("no"),
                                   ", ".join(found_ids)))
    updated, gt_report = verify_queries_ground_truth(questions, rows)
    if not gt_report["ok"]:
        errors.append("ground truth exact-ID lookup failed")
    by_id = {}
    for row in rows:
        if row["id"]:
            by_id.setdefault(row["id"], []).append(row)
    content_checks = []
    source_family_ok = True
    for question in updated:
        if question["category"] == "absent":
            continue
        declared_family = question.get("source_family")
        for target_id in question["target_ids"]:
            if question["category"] == "trace":
                continue
            locations = by_id.get(target_id, [])
            distinct_sources = sorted({row["src"] for row in locations})
            if len(distinct_sources) != 1:
                errors.append("%s target %s is not unique by ID lookup "
                              "(sources=%s)" % (
                                  question["no"], target_id,
                                  distinct_sources))
            if question["category"] in ("rewrite", "paraphrase"):
                row_text = locations[0]["text"] if locations else ""
                overlap = _content_overlap(question["q"], row_text)
                content_checks.append({
                    "no": question["no"], "target_id": target_id,
                    "overlap_terms": overlap[:5],
                    "ok": bool(overlap),
                })
                if not overlap:
                    errors.append(
                        "%s target %s has no content-word overlap with the "
                        "question (generic-template exclusion rule)"
                        % (question["no"], target_id))
        if question["category"] in ("literal", "rewrite", "paraphrase"):
            allowed_families = FAMILY_SETS.get(declared_family) if (
                declared_family) else None
            if not allowed_families:
                source_family_ok = False
                errors.append(
                    "%s source_family %r is missing or unknown for %s"
                    % (question["no"], declared_family,
                       question["category"]))
                continue
            for target_id in question["target_ids"]:
                locations = by_id.get(target_id, [])
                mismatched = sorted({
                    row["family"] for row in locations
                    if row["family"] not in allowed_families})
                if not locations or mismatched:
                    source_family_ok = False
                    errors.append(
                        "%s source_family %s does not match target %s "
                        "row family %s" % (
                            question["no"], declared_family, target_id,
                            mismatched or ["<missing>"]))
        elif declared_family is not None:
            source_family_ok = False
            errors.append(
                "%s %s question must have null source_family"
                % (question["no"], question["category"]))
    return {
        "ok": not errors,
        "total": total,
        "category_counts": counts,
        "public_category_counts": public_counts,
        "source_family_counts": family_counts,
        "public_source_family_counts": public_source_family_counts,
        "record_id_free_ok": record_id_free_ok,
        "source_family_ok": source_family_ok,
        "rewrite_count": counts.get("rewrite", 0),
        "ground_truth_ok": gt_report["ok"],
        "content_word_checks": content_checks,
        "errors": errors,
        "questions": updated,
    }


def _content_overlap(question_text, row_text):
    """Heuristic content-word overlap: CJK bigrams + alnum/date tokens."""
    stop = {"什么", "怎么", "怎样", "如何", "是否", "为何", "哪些", "之后",
            "之前", "会不会", "有没有", "那件", "件事", "这个", "那个"}
    terms = []
    for run in re.findall(r"[\u3400-\u9fff]+", question_text or ""):
        for index in range(len(run) - 1):
            bigram = run[index:index + 2]
            if bigram not in stop:
                terms.append(bigram)
    for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9._:-]{1,}", question_text
                            or ""):
        if len(token) >= 2:
            terms.append(token)
    found = []
    for term in terms:
        if term in (row_text or ""):
            found.append(term)
    return sorted(set(found))


def _hide_holdout_details(validation, holdout_path):
    """Metadata-only report for the private holdout (no question text)."""
    return {
        "validation_ok": validation["ok"],
        "total": validation["total"],
        "category_counts": validation["category_counts"],
        "public_category_counts": validation["public_category_counts"],
        "source_family_counts": validation.get("source_family_counts"),
        "public_source_family_counts": validation.get(
            "public_source_family_counts"),
        "record_id_free_ok": validation.get("record_id_free_ok"),
        "source_family_ok": validation.get("source_family_ok"),
        "rewrite_count": validation["rewrite_count"],
        "ground_truth_ok": validation["ground_truth_ok"],
        "content_word_ok": all(
            item["ok"] for item in validation["content_word_checks"]),
        "error_count": len(validation["errors"]),
        "errors": [
            error for error in validation["errors"]
            if "target " not in error
        ],
        "holdout_file": holdout_path,
        "holdout_sha256": sha256_file(holdout_path),
        "note": (
            "Holdout questions are not public during implementation; only "
            "counts and fingerprint are reported. Private/local-only: do not "
            "include in release materials or share with D2 implementers. "
            "No benchmark run or tuning was performed against this set."),
    }


def command_freeze(args):
    project_root = os.path.abspath(args.project_root)
    material_dir = os.path.abspath(args.material_dir)
    gov_dir = os.path.join(project_root, ".governance")
    frozen_dir = os.path.join(material_dir, "frozen-corpus")
    manifest_path = os.path.join(material_dir, "corpus-manifest.json")
    frozen_exists = os.path.isdir(frozen_dir)
    manifest_exists = os.path.exists(manifest_path)
    if frozen_exists or manifest_exists:
        if not getattr(args, "force", False):
            message = (
                "error: frozen corpus already exists at %s (manifest: %s); "
                "refusing to overwrite the frozen baseline. Run prepare with "
                "--force only when intentionally re-freezing." % (
                    frozen_dir, manifest_path))
            print(message, file=sys.stderr)
            return 1
        if frozen_exists:
            shutil.rmtree(frozen_dir)
        if manifest_exists:
            os.remove(manifest_path)
    manifest = build_corpus_manifest(gov_dir, freeze_dir=frozen_dir)
    write_json(manifest_path, manifest)
    source = read_json(args.source_queries)
    public = normalize_queries(source, args.source_queries)
    rows, _sources = parse_rows(frozen_dir)
    updated, gt_report = verify_queries_ground_truth(
        public["questions"], rows, accept_updates=True)
    public["questions"] = updated
    public["ground_truth"] = {
        "ok": gt_report["ok"],
        "verified_at": utc_now_from_baseline(),
        "report": gt_report,
    }
    public_path = os.path.join(material_dir, "public-queries.json")
    write_json(public_path, public)
    out = {
        "ok": manifest["frozen_verified"] and gt_report["ok"],
        "manifest_path": manifest_path,
        "manifest_sha256": manifest["manifest_sha256"],
        "corpus_files": manifest["file_count"],
        "corpus_bytes": manifest["total_bytes"],
        "corpus_rows": manifest["row_count"],
        "public_questions": len(updated),
        "public_questions_path": public_path,
        "ground_truth_changes": [
            {"no": row["no"], "changes": row["changes"]}
            for row in gt_report["questions"] if row["changes"]],
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


def utc_now_from_baseline():
    from baseline import utc_now  # noqa: PLC0415
    return utc_now()


def command_run(args):
    parse_started = time.perf_counter()
    rows, sources = parse_rows(args.corpus_dir)
    parse_seconds = time.perf_counter() - parse_started
    payload = read_json(args.queries)
    if not isinstance(payload.get("questions"), list):
        raise SystemExit("queries file must contain a questions list")
    questions = payload["questions"]
    started = time.perf_counter()
    benchmark = run_benchmark(
        rows, sources, questions, work_dir=args.work_dir,
        journal_mode=args.journal_mode)
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "E4 controlled search benchmark",
        "corpus_dir": os.path.abspath(args.corpus_dir),
        "queries_path": os.path.abspath(args.queries),
        "queries_sha256": sha256_file(args.queries),
        "journal_mode_requested": args.journal_mode,
        "journal_mode_binding": (
            "default rollback-journal mode (D0 threshold binding per "
            "architecture §5.5); WAL is not enabled"),
        "environment": {
            "python": sys.version.split()[0],
            "sqlite_version": sqlite3.sqlite_version,
        },
        "parse_seconds": round(parse_seconds, 4),
        "benchmark_seconds": round(time.perf_counter() - started, 3),
        "corpus_files": len(sources),
        "corpus_bytes": sum(item["bytes"] for item in sources),
        "rows": len(rows),
        "id_rows": sum(1 for row in rows if row["id"]),
    })
    result.update(benchmark)
    if args.current_entry:
        result["current_entry_contrast"] = run_current_entry_contrast(
            args.project_root, payload["questions"], timeout=args.timeout)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "ground_truth_ok": result["ground_truth"]["ok"],
        "variants": {name: {
            "build_seconds": item["build_seconds"],
            "journal_mode": item["journal_mode"],
            "db_over_source": item["db_over_source"]}
            for name, item in result["variants"].items()},
        "rewrite_top5_big_or": result["summary"]["by_method"]["big-or"][
            "rewrite_top5"],
        "id_exact": result["summary"]["id_exact"],
    }, ensure_ascii=False))
    return 0


def command_check_holdout(args):
    rows, _sources = parse_rows(args.corpus_dir)
    payload = read_json(args.holdout)
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(questions, list):
        raise SystemExit("holdout file must contain a questions list")
    validation = validate_holdout_queries(questions, rows)
    metadata = _hide_holdout_details(validation, args.holdout)
    if args.out:
        write_json(args.out, metadata)
    print(json.dumps(metadata, ensure_ascii=False))
    return 0 if validation["ok"] else 1


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 controlled search benchmark")
    sub = parser.add_subparsers(dest="command", required=True)

    freeze = sub.add_parser("prepare", help="freeze corpus + lock public set")
    freeze.add_argument("--project-root", required=True)
    freeze.add_argument("--material-dir", required=True)
    freeze.add_argument("--source-queries", required=True)
    freeze.add_argument(
        "--force", action="store_true",
        help="explicitly replace an existing frozen-corpus/manifest "
             "(default refuses to overwrite the frozen baseline)")
    freeze.set_defaults(func=command_freeze)

    run = sub.add_parser("run", help="execute the 15-question benchmark")
    run.add_argument("--corpus-dir", required=True)
    run.add_argument("--queries", required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--work-dir", default=None)
    run.add_argument("--journal-mode", choices=("default", "wal"),
                     default="default")
    run.add_argument("--current-entry", action="store_true")
    run.add_argument("--project-root", default=".")
    run.add_argument("--timeout", type=int, default=120)
    run.set_defaults(func=command_run)

    check = sub.add_parser("check-holdout", help="validate private holdout")
    check.add_argument("--corpus-dir", required=True)
    check.add_argument("--holdout", required=True)
    check.add_argument("--out", default=None)
    check.set_defaults(func=command_check_holdout)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
