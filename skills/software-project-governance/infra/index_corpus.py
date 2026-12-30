"""Corpus scope, row parsing and relation extraction for the D1 index.

Scope follows docs/architecture/governance-records-evolution-design.md
sections 4.2 and 7.1:

* the four hot ledgers (plan-tracker.md, evidence-log.md, decision-log.md,
  risk-log.md);
* ``archive/**/*.md`` except ``archive/index.md`` and ``archive/.migration/``;
* remaining top-level governance-root Markdown files, excluding review
  reports (file name contains ``review`` unless it is a workorder, or a
  ``review_recorded`` authority-ledger event points at it).  ``materials/``
  directories are never walked.

Parsing is physical-line based.  Blank lines, table header rows (the row
immediately before a separator) and separator rows are skipped.  Rows are
classified into three kinds: ``title`` (``## ID`` heading), ``ref`` (quoted
``> | ... |`` reference row) and ``row`` (ordinary table row).  Every parsed
row keeps its raw line text for ``records.text`` (DEC-698) and a row
fingerprint over the normalized line (LF, no trailing newline).

``refs[...]`` markers of kinds ``governance_id`` and ``evidence`` become
``relations(src_id, rel_type='refs', dst_id)`` edges (D1 keeps only these two
id-graph ref kinds; other ref kinds such as ``repo_file``, ``git_object``,
``url`` and ``human_observation`` stay in the raw ``records.text`` but are
not relation edges); a reference row that dual-writes the same id as a title
row in the same file becomes a ``(id, 'ref', id)`` edge.  Reference rows
remain in ``records`` with ``kind='ref'`` for provenance but are never search
hits (the title row is the hit).

Chinese search uses a shadow encoding: ``cjk_shadow_text`` keeps only the CJK
runs and separates their characters with spaces (a one-character non-CJK
sentinel token separates distinct runs) so the unicode61 tokenizer emits one
token per Chinese character, and queries issue the bigrams of the query as
adjacent phrase pairs (``"字 字"`` OR-joined).  This is the unicode61-tokenized
Chinese bigram matching mode of ``records_fts_cjk`` and keeps the cold build
inside the D0 2-second budget.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re

HOT_FILES = (
    "plan-tracker.md",
    "evidence-log.md",
    "decision-log.md",
    "risk-log.md",
)
HOT_FAMILIES = {
    "plan-tracker.md": "plan",
    "evidence-log.md": "evidence",
    "decision-log.md": "decision",
    "risk-log.md": "risk",
}
ARCHIVE_INDEX_REL = "archive/index.md"
ARCHIVE_EXCLUDED_DIR = ".migration"
MATERIALS_DIR = "materials"
PRIORITY_CELLS = frozenset(("P0", "P1", "P2", "P3"))

ID_PAT = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?$")
ID_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?)(?![A-Za-z0-9])"
)
HEADING_ID_RE = re.compile(
    r"^([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+)(?:\s*[:：]|\s|$)"
)
UNIT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+\.(?:inner|outer|unit))(?![A-Za-z0-9])"
)
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
CJK_RUN_SEPARATOR = "x"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATE_FIND_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
REF_RE = re.compile(r"refs\[(\w+):([A-Za-z0-9_.\-]+)=[^\]]*\]")

BRIEF_MAX_CHARS = 60
BRIEF_PARTIAL_MIN_CHARS = 8
WS_NEEDS_NORMALIZE_RE = re.compile(r"[^\S ]|^ | $|  ")
TASK_HEADER_TOKENS = (
    "对应任务", "关联任务", "关联task", "任务id", "task", "任务",
)
DATE_HEADER_TOKENS = ("日期", "date")
UNIT_HEADER_TOKENS = ("工作单元", "单元", "unit")
SUMMARY_HEADER_TOKENS = (
    "事项", "主题", "风险/阻塞描述", "风险描述", "证据说明", "摘要",
    "任务描述", "描述", "说明", "title", "description",
)
TYPE_HEADER_TOKENS = ("证据类型", "记录类型", "类型")
GATE_HEADER_TOKENS = ("gate", "关联门", "门")
CONCLUSION_HEADER_TOKENS = (
    "审查结论", "结论", "审查结果", "当前状态", "状态", "备注",
)
# Same truncation rule as loop_materials._summary: the descriptive prefix
# before structured-fact / evidence-basis markers, code fences or JSON.
SUMMARY_MARKER_RE = re.compile(
    r"结构化事实\s*[:：]|事实依据\s*[:：]|```|[\[{]\s*[\"{]")
SENTENCE_END_RE = re.compile(r"[。！？!?]")


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def normalize_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize_ws(text):
    if not text:
        return ""
    if WS_NEEDS_NORMALIZE_RE.search(text) is None:
        return text
    return " ".join(text.split())


def cjk_shadow_text(text):
    """CJK runs with space-separated characters for phrase-based bigrams."""
    runs = CJK_RUN_RE.findall(text or "")
    if not runs:
        return ""
    return (" " + CJK_RUN_SEPARATOR + " ").join(" ".join(run) for run in runs)


def cjk_bigrams(query):
    """Return adjacent CJK character pairs (2-char strings) from a query."""
    pairs = []
    for run in CJK_RUN_RE.findall(query or ""):
        if len(run) < 2:
            continue
        for index in range(len(run) - 1):
            pairs.append(run[index:index + 2])
    return pairs


def family_of(relpath):
    base = os.path.basename(relpath)
    if base in HOT_FAMILIES:
        return HOT_FAMILIES[base]
    parts = relpath.replace("\\", "/").split("/")
    if len(parts) >= 2 and parts[0] == "archive":
        return "archive-" + parts[1]
    return "other"


def review_report_names(governance_root):
    """Basenames referenced by ``review_recorded`` events (if any)."""
    path = os.path.join(str(governance_root), "authority-ledger", "events.jsonl")
    names = set()
    if not os.path.isfile(path):
        return names
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line or '"report_path"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("kind") != "review_recorded":
                    continue
                payload = event.get("payload") or {}
                report_path = payload.get("report_path")
                if isinstance(report_path, str) and report_path:
                    names.add(os.path.basename(report_path.replace("\\", "/")))
    except OSError:
        return names
    return names


def _is_review_report_name(name, recorded_names):
    lowered = name.lower()
    if "workorder" in lowered:
        return False
    if "review" in lowered:
        return True
    return name in recorded_names


def corpus_files(governance_root):
    """Return sorted-within-group relative posix paths in index scope."""
    root = str(governance_root)
    files = []
    for name in HOT_FILES:
        if os.path.isfile(os.path.join(root, name)):
            files.append(name)
    archive_root = os.path.join(root, "archive")
    archive_files = []
    if os.path.isdir(archive_root):
        for dirpath, dirnames, filenames in os.walk(archive_root):
            dirnames[:] = sorted(
                name for name in dirnames if name != ARCHIVE_EXCLUDED_DIR)
            parts = os.path.relpath(dirpath, root).replace("\\", "/").split("/")
            if ARCHIVE_EXCLUDED_DIR in parts:
                continue
            for name in sorted(filenames):
                if not name.endswith(".md"):
                    continue
                rel = os.path.relpath(
                    os.path.join(dirpath, name), root).replace("\\", "/")
                if rel == ARCHIVE_INDEX_REL:
                    continue
                archive_files.append(rel)
    files.extend(sorted(archive_files))
    recorded = review_report_names(governance_root)
    top_level = []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        entries = []
    for name in entries:
        if not name.endswith(".md"):
            continue
        if name in HOT_FILES:
            continue
        full = os.path.join(root, name)
        if not os.path.isfile(full):
            continue
        if _is_review_report_name(name, recorded):
            continue
        top_level.append(name)
    files.extend(top_level)
    return files


def stat_sources(governance_root, rel_paths=None):
    """Return ``{rel_path: (mtime_ns, size)}`` for the current corpus."""
    if rel_paths is None:
        rel_paths = corpus_files(governance_root)
    result = {}
    root = str(governance_root)
    for rel in rel_paths:
        try:
            stat = os.stat(os.path.join(root, *rel.split("/")))
        except OSError:
            continue
        result[rel] = (stat.st_mtime_ns, stat.st_size)
    return result


def _strip_quotes(text):
    s = text.strip()
    while s.startswith(">"):
        s = s[1:].lstrip()
    return s


def _leading_core(stripped):
    return _strip_quotes(stripped) if stripped.startswith(">") else stripped


def _split_cells(core):
    body = core
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    if not body:
        return []
    return [cell.strip() for cell in body.split("|")]


def _clean_id_cell(cell):
    return cell.strip().strip("*").strip()


def _is_separator_cells(cells):
    if not cells:
        return False
    return all(cell and SEPARATOR_CELL_RE.match(cell) for cell in cells)


def _is_separator_line(core):
    """Fast separator check without splitting a full table row."""
    if not core.startswith("|"):
        return False
    body = core.strip()
    if "-" not in body:
        return False
    for char in body:
        if char not in "|-: \t":
            return False
    return _is_separator_cells(_split_cells(core))


def _table_context(lines):
    """Find table headers and skipped header/separator lines.

    Ledger tables are separated by blank lines, prose or metadata comments
    (for example the historical authorization lines in decision-log.md).
    A header discovered before a separator is therefore propagated to later
    pipe rows with the same column count until another table header appears.
    Rows with a different cell count are not mapped (older compact rows keep
    their heuristic extraction and never read the wrong header column).
    """
    skip = set()
    table_starts = {}
    total = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        core = _leading_core(stripped)
        if not core.startswith("|") or not _is_separator_line(core):
            continue
        skip.add(index)
        header_cells = None
        if index > 0:
            previous = lines[index - 1].strip()
            prev_core = _leading_core(previous)
            if prev_core.startswith("|") and not _is_separator_line(prev_core):
                skip.add(index - 1)
                header_cells = _split_cells(prev_core)
        if header_cells:
            table_starts[index] = header_cells
    headers = {}
    current = None
    for index in range(total):
        if index in table_starts:
            current = table_starts[index]
            continue
        if index in skip:
            continue
        stripped = lines[index].strip()
        if not stripped:
            continue
        core = _leading_core(stripped)
        if not core.startswith("|") or current is None:
            continue
        if _cell_count(core) == len(current):
            headers[index] = current
    return skip, headers


def _cell_count(core):
    body = core
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    if not body:
        return 0
    return body.count("|") + 1


def parse_id(cells):
    """ID from column 0, or column 1 when column 0 is a plan priority."""
    first = _clean_id_cell(cells[0]) if cells else ""
    if ID_PAT.match(first):
        return first
    if first in PRIORITY_CELLS and len(cells) > 1:
        second = _clean_id_cell(cells[1])
        if ID_PAT.match(second):
            return second
    return None


@functools.lru_cache(maxsize=512)
def _header_col_cached(header, tokens):
    normalized = [cell.casefold() for cell in header]
    for token in tokens:
        needle = token.casefold()
        for index, value in enumerate(normalized):
            if needle in value:
                return index
    return None



@functools.lru_cache(maxsize=1024)
def _columns_for(header):
    """Column indices (task, date, unit, summary) for one header row."""
    return (
        _header_col_cached(header, tuple(TASK_HEADER_TOKENS)),
        _header_col_cached(header, tuple(DATE_HEADER_TOKENS)),
        _header_col_cached(header, tuple(UNIT_HEADER_TOKENS)),
        _header_col_cached(header, tuple(SUMMARY_HEADER_TOKENS)),
    )


@functools.lru_cache(maxsize=1024)
def _brief_columns_for(header):
    """Column indices (type, gate, conclusion) for §7.5 structured briefs."""
    return (
        _header_col_cached(header, tuple(TYPE_HEADER_TOKENS)),
        _header_col_cached(header, tuple(GATE_HEADER_TOKENS)),
        _header_col_cached(header, tuple(CONCLUSION_HEADER_TOKENS)),
    )


def _first_id_token(text, exclude=None):
    if not text:
        return None
    for match in ID_TOKEN_RE.finditer(text):
        token = match.group(1)
        if token != exclude:
            return token
    return None


def _extract_date(cells, cols, raw_text):
    if cols is not None:
        col = cols[1]
        if col is not None and col < len(cells):
            cell = cells[col]
            if len(cell) <= 14:
                cleaned = cell.strip().strip("*")
                if (len(cleaned) >= 10 and cleaned[4] == "-"
                        and cleaned[7] == "-" and cleaned[:4].isdigit()):
                    return cleaned[:10]
            match = DATE_FIND_RE.search(cell)
            if match:
                return match.group(0)
    for cell in cells or ():
        length = len(cell)
        if length <= 14:
            cleaned = cell.strip().strip("*")
            if (len(cleaned) >= 10 and cleaned[4] == "-"
                    and cleaned[7] == "-" and cleaned[:4].isdigit()):
                return cleaned[:10]
        if length <= 60 and "-" in cell and "20" in cell:
            match = DATE_FIND_RE.search(cell)
            if match:
                return match.group(0)
    if not cells and raw_text:
        match = DATE_FIND_RE.search(raw_text[:200])
        if match:
            return match.group(0)
    return None


def _extract_task_id(cells, cols, own_id, family, raw_text):
    if family in ("plan", "archive-tasks"):
        return own_id
    if cols is not None:
        col = cols[0]
        if col is not None and col < len(cells):
            token = _first_id_token(cells[col], exclude=own_id)
            if token:
                return token
    if cells:
        for index, cell in enumerate(cells):
            if index == 0 and own_id and _clean_id_cell(cell) == own_id:
                continue
            if len(cell) > 200:
                cell = cell[:200]
            token = _first_id_token(cell, exclude=own_id)
            if token:
                return token
        return None
    if own_id and raw_text:
        position = raw_text.find(own_id)
        tail = raw_text[position + len(own_id):] if position >= 0 else raw_text
        return _first_id_token(tail, exclude=own_id)
    return _first_id_token(raw_text, exclude=own_id)


def _extract_unit_id(cells, cols, raw_text):
    if cols is not None:
        col = cols[2]
        if col is not None and col < len(cells):
            value = cells[col].strip()
            if value:
                return value
    text = " ".join(cells) if cells else (raw_text or "")
    if (".inner" not in text and ".outer" not in text
            and ".unit" not in text):
        return None
    match = UNIT_TOKEN_RE.search(text)
    return match.group(1) if match else None


def _extract_summary(cells, cols, kind, heading_text, row_id=None):
    if kind == "title":
        return heading_text
    if cols is not None:
        col = cols[3]
        if col is not None and col < len(cells):
            value = cells[col]
            if value:
                return value
    best = ""
    for value in cells:
        if not value or value in PRIORITY_CELLS:
            continue
        if row_id and value == row_id:
            continue
        if len(value) <= 12 and ("-" in value or value.isdigit()):
            continue
        if value.startswith("refs["):
            continue
        if len(value) > len(best):
            best = value
    return best


def summary_before_markers(value):
    """Descriptive cell prefix before structured markers (loop_materials rule)."""
    if not value:
        return ""
    if ("事实依据" not in value and "结构化事实" not in value
            and "```" not in value and '"' not in value and "{" not in value):
        return normalize_ws(value)
    return normalize_ws(SUMMARY_MARKER_RE.split(value, maxsplit=1)[0])


def first_sentence(value):
    prefix = summary_before_markers(value)
    if not prefix:
        return ""
    if ("。" not in prefix and "！" not in prefix and "？" not in prefix
            and "!" not in prefix and "?" not in prefix):
        return prefix
    return SENTENCE_END_RE.split(prefix, maxsplit=1)[0].strip()


def _brief_field(cell):
    if not cell:
        return ""
    value = summary_before_markers(cell)
    if not value or value.startswith("refs["):
        return ""
    if value in ("—", "-", "无", "none", "n/a", "N/A"):
        return ""
    return value


def _cell_at(cells, column):
    if column is None or column < 0 or column >= len(cells):
        return ""
    return cells[column]


def compose_brief(parts, limit=BRIEF_MAX_CHARS, normalized=False):
    """Deterministic <=limit-char brief from ordered parts (deduplicated).

    Fields are appended in order; a field is truncated only when at least
    BRIEF_PARTIAL_MIN_CHARS remain (so short tail fields such as a task id
    are dropped cleanly instead of leaving a one-character fragment).
    """
    pieces = []
    used = 0
    for part in parts:
        if not part:
            continue
        sample = part[:limit * 4] if len(part) > limit * 4 else part
        value = sample if normalized else normalize_ws(sample)
        if not value or value in pieces:
            continue
        if pieces:
            previous = pieces[-1]
            if (value.startswith(previous) and len(value) > len(previous)
                    and value[len(previous)] in " \t:：,，;；"):
                value = value[len(previous):].lstrip(" \t:：,，;；")
                if not value or value in pieces:
                    continue
        separator = 1 if pieces else 0
        remaining = limit - used - separator
        if remaining <= 0:
            break
        if len(value) <= remaining:
            pieces.append(value)
            used += separator + len(value)
        elif remaining >= BRIEF_PARTIAL_MIN_CHARS:
            cut = value[:remaining].rstrip()
            if cut and cut not in pieces:
                pieces.append(cut)
            break
        else:
            break
        if used >= limit:
            break
    return " ".join(pieces)[:limit].strip()


def _row_brief(cells, header, kind, summary, row_id, date, task_id,
               heading_text=""):
    """§7.5 brief: structured fields then description's first sentence.

    Order: id, type, date, task, gate, conclusion, description.  The
    description is truncated at structured-fact/evidence-basis markers (same
    rule as loop_materials._summary) and only its first sentence is kept.
    """
    type_value = gate = conclusion = ""
    if kind == "title":
        description = first_sentence(heading_text or "")
    elif header:
        brief_cols = _brief_columns_for(tuple(header))
        type_value = _cell_at(cells, brief_cols[0])
        gate = _cell_at(cells, brief_cols[1])
        conclusion = _cell_at(cells, brief_cols[2])
        description = first_sentence(summary or "")
    else:
        description = first_sentence(summary or "")
    return compose_brief([
        row_id or "",
        _brief_field(type_value),
        date or "",
        task_id or "",
        _brief_field(gate),
        _brief_field(conclusion),
        description,
    ], BRIEF_MAX_CHARS, normalized=True)


def _heading_title(content, own_id):
    rest = content
    if rest.startswith(own_id):
        rest = rest[len(own_id):]
    rest = rest.lstrip(" :：")
    return rest.strip()


def parse_file(governance_root, rel_path, raw=None):
    """Parse one source file into row dicts (deterministic, read-only)."""
    if raw is None:
        full = os.path.join(str(governance_root), *rel_path.split("/"))
        with open(full, "rb") as handle:
            raw = handle.read()
    text = normalize_newlines(raw.decode("utf-8", "replace"))
    lines = text.split("\n")
    skip, headers = _table_context(lines)
    family = family_of(rel_path)
    rows = []
    for index, line in enumerate(lines):
        if index in skip:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            core = _strip_quotes(stripped)
            quoted = True
        else:
            core = stripped
            quoted = False
        if core.startswith("|"):
            cells = _split_cells(core)
            row_id = parse_id(cells)
            if row_id is None and len(cells) < 3:
                continue
            header = headers.get(index)
            cols = _columns_for(tuple(header)) if header else None
            kind = "ref" if quoted else "row"
            date = _extract_date(cells, cols, line)
            task_id = _extract_task_id(cells, cols, row_id, family, core)
            unit_id = None
            if cols is not None and cols[2] is not None and cols[2] < len(cells):
                unit_value = cells[cols[2]].strip()
                if unit_value:
                    unit_id = unit_value
            elif (".inner" in core or ".outer" in core
                  or ".unit" in core):
                match = UNIT_TOKEN_RE.search(core)
                if match:
                    unit_id = match.group(1)
            if cols is not None and cols[3] is not None and cols[3] < len(cells):
                summary = cells[cols[3]]
            else:
                summary = _extract_summary(cells, None, kind, "", row_id)
            if summary:
                brief = _row_brief(
                    cells, header, kind, summary, row_id, date, task_id)
            else:
                brief = compose_brief([row_id, date, task_id, core])
            rows.append({
                "id": row_id,
                "kind": kind,
                "family": family,
                "task_id": task_id,
                "unit_id": unit_id,
                "date": date,
                "source_path": rel_path,
                "line_start": index + 1,
                "line_end": index + 1,
                "row_sha256": sha256_text(line),
                "brief": brief,
                "text": line,
            })
            continue
        if stripped.startswith("## "):
            content = stripped[3:].strip()
            match = HEADING_ID_RE.match(content)
            if not match:
                continue
            row_id = match.group(1)
            if not ID_PAT.match(row_id):
                continue
            heading_text = _heading_title(content, row_id)
            date = _extract_date([], None, content)
            task_id = _extract_task_id(
                [], None, row_id, family, heading_text or content)
            unit_id = _extract_unit_id([], None, content)
            brief = _row_brief(
                [], None, "title", "", row_id, date, task_id, heading_text)
            rows.append({
                "id": row_id,
                "kind": "title",
                "family": family,
                "task_id": task_id,
                "unit_id": unit_id,
                "date": date,
                "source_path": rel_path,
                "line_start": index + 1,
                "line_end": index + 1,
                "row_sha256": sha256_text(line),
                "brief": brief,
                "text": line,
            })
    return rows


def parse_corpus(governance_root, rel_paths=None, errors=None):
    """Parse all in-scope files, skipping unreadable files per-file.

    When ``errors`` is a list, one structured entry per skipped file is
    appended (path + error text) so fallback callers can report it.
    """
    if rel_paths is None:
        rel_paths = corpus_files(governance_root)
    rows = []
    for rel in rel_paths:
        try:
            file_rows = parse_file(governance_root, rel)
        except OSError as exc:
            if errors is not None:
                errors.append({
                    "path": rel,
                    "error_detail": "%s: %s" % (type(exc).__name__, exc),
                })
            continue
        rows.extend(file_rows)
    return rows


def extract_relations(rows):
    """Return sorted unique (src_id, rel_type, dst_id) edges for rows.

    Only ``refs[governance_id:...]`` and ``refs[evidence:...]`` markers become
    ``refs`` edges; other ref kinds remain in records.text only (D1 scope).
    """
    title_ids = {}
    for row in rows:
        if row.get("kind") == "title" and row.get("id"):
            title_ids.setdefault(row["source_path"], set()).add(row["id"])
    edges = set()
    for row in rows:
        row_id = row.get("id")
        if not row_id:
            continue
        for match in REF_RE.finditer(row.get("text") or ""):
            kind, target = match.group(1), match.group(2)
            if kind in ("governance_id", "evidence"):
                edges.add((row_id, "refs", target))
        if (row.get("kind") == "ref"
                and row_id in title_ids.get(row["source_path"], ())):
            edges.add((row_id, "ref", row_id))
    return sorted(edges)
