"""Reference-unit parsing and validation (design §4.2; shared D11/D13/G1).

The reference unit is the smallest verifiable object named by a citation:

* a numbered record (EVD/DEC/RISK/REVIEW/task ids) is keyed by its id and
  carries the SHA-256 of the referenced line text;
* an unnumbered record is keyed by path + line-text SHA-256 (indexed ledger
  rows are located by line fingerprint across hot + archive; unindexed files
  are located strictly by path inside the governance root);
* an immutable object is keyed by path + whole-file SHA-256.

The grammar is fixed by the architecture record (§4.2):

    ID（路径，行文本 sha256 <64hex>）
    路径，行文本 sha256 <64hex>
    路径（文件 sha256 <64hex>）

Fullwidth/halfwidth parentheses and commas and optional whitespace are
tolerated; fingerprints must be complete 64-character lowercase hex.
``refs[...]`` markers, backtick code spans and the row's own id are excluded
from token scanning.

Read-only and stdlib + ``index_corpus`` only (3.9 compatible).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat

import index_corpus

FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: Known governance record-ID families (DEC-713 / DEC-712): only bare tokens
#: from these families are citation-origin findings.  Collected from the
#: authoritative vocabularies already in the repository — governance_store
#: ``_RECORD_ID_FAMILIES`` (DEC/EVD/RISK/REVIEW/RECO/TRIAGE),
#: task_priority ``_TASK_FAMILY_PREFIXES`` / ``_CROSS_ENTITY_PREFIXES``
#: (FEAT/FIX/REL/MAINT/AUDIT/DOC/DESIGN/REQ/VAL/QA/TOOL/ADR/... plus the
#: plan/requirement/task families), DEC-713's explicit list (Q/QA/TOOL/ADR),
#: authority-ledger recheck obligations (RECHECK), and families observed in
#: the live ledgers/plan-tracker/archive task tables (CR/REV/EXC/FX/OPS/UXGAP
#: plus DSR/TEST row ids from load_ledger_index.by_id).  Algorithm,
#: priority, round, line-reference and note tokens (SHA-256, UTF-8, K-1,
#: P0-1, M-0, R1-20261213, G-1, F-02) are deliberately NOT families: they
#: are not locatable governance records and cannot satisfy a line fingerprint.
RECORD_ID_FAMILIES = frozenset({
    "DEC", "EVD", "REVIEW", "RISK", "RECO", "TRIAGE", "RECHECK",
    "ADR", "Q", "QA", "EXC", "OPS", "UXGAP", "DSR", "TEST",
    "FIX", "REL", "AUDIT", "REQ", "FMT", "DIAG", "MAINT", "SYSGAP", "TD",
    "DESIGN", "VAL", "CLEANUP", "PRINCIPLE", "TASK", "RESEARCH", "ACCEPT",
    "INIT", "PLAN", "FEAT", "DOC", "TOOL", "TIER", "CONSTRAINT",
    "CR", "REV", "FX",
})


def is_record_id_token(token):
    """True when *token* belongs to a known governance record-ID family."""
    text = str(token or "")
    if "-" not in text:
        return False
    return text.split("-", 1)[0] in RECORD_ID_FAMILIES

#: D2 merge-date constant (design §3 "新增行边界").  Rows dated strictly later
#: than this value are in scope.  D6 flipping Check 44 to FAIL requires a
#: coordinated change of citation_domain POSTURE/POSTURE_SEVERITY/
#: CITATION_ISSUE_COUNT, registry ADVISORY_SEGMENTS, release_gate_classes
#: CHECK_CLASSES and the health section wiring — not a single constant — and
#: must plan migration for rows written during the 0.104.0 WARN window.
CITATION_ORIGIN_EFFECTIVE_DATE = "2026-12-31"

# Safe path characters include + % # @ and spaces inside slash-separated
# segments; normalize_rel_path still rejects drive/UNC/.. escapes.  The first
# segment cannot start with whitespace so prose before a path is not swallowed.
_SEGMENT_CHARS = r"A-Za-z0-9_+\-%#@.\u3400-\u4dbf\u4e00-\u9fff"
_PATH_CHARS = _SEGMENT_CHARS + r" /\\"
_PATH_PATTERN = (
    r"[" + _SEGMENT_CHARS + r"]+(?:[/\\][" + _SEGMENT_CHARS + r" ]+)*"
)
_ID_TOKEN = r"(?<![A-Za-z0-9])(?P<id>[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?)(?![A-Za-z0-9])"

_NUMBERED_REF_RE = re.compile(
    _ID_TOKEN
    + r"\s*[（(]\s*(?P<path>[^（）()，,]+?)\s*[，,]\s*"
    r"(?:行文本\s*sha256|line\s*sha256)\s*[:：=]?\s*"
    r"(?P<fingerprint>[0-9a-f]{64})(?![0-9a-f])\s*[）)]"
)
_OBJECT_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\\-])(?P<path>" + _PATH_PATTERN + r")"
    r"\s*[（(]\s*(?:文件\s*sha256|file\s*sha256)\s*[:：=]?\s*"
    r"(?P<fingerprint>[0-9a-f]{64})(?![0-9a-f])\s*[）)]"
)
_UNNUMBERED_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\\-])(?P<path>" + _PATH_PATTERN + r")"
    r"\s*[，,]\s*(?:行文本\s*sha256|line\s*sha256)\s*[:：=]?\s*"
    r"(?P<fingerprint>[0-9a-f]{64})(?![0-9a-f])"
)
_INVALID_UNNUMBERED_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\\-])(?P<path>" + _PATH_PATTERN + r")"
    r"\s*[，,]\s*(?:行文本\s*sha256|line\s*sha256)\s*[:：=]?\s*"
    r"(?P<token>[^\s，,。；;）)]+)"
)
_INVALID_OBJECT_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\\-])(?P<path>" + _PATH_PATTERN + r")"
    r"\s*[（(]\s*(?:文件\s*sha256|file\s*sha256)\s*[:：=]?\s*"
    r"(?P<token>[^\s）)]+)\s*[）)]"
)
_ID_PAREN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<id>[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+(?:-[A-Z0-9]*)?)(?![A-Za-z0-9])"
    r"\s*[（(]"
)
_CODE_SPAN_RE = re.compile(r"`+[^`]*`+")
_REFS_SPAN_RE = re.compile(r"refs\[[^\]]*\]")
_SHA256_TOKEN_RE = re.compile(
    r"sha256\s*[:：=]?\s*(?P<token>[^\s，,。；;）)]+)", re.IGNORECASE)


def _mask_ranges(mask, start, end):
    for index in range(max(0, start), min(len(mask), end)):
        mask[index] = True


def _masked(mask, index):
    return 0 <= index < len(mask) and mask[index]


def _span_masked(mask, start, end):
    return any(_masked(mask, index) for index in range(start, end))


def _strip_path_cell(value):
    text = str(value or "").strip()
    if len(text) >= 2 and text.startswith("`") and text.endswith("`"):
        text = text[1:-1].strip()
    return text


def _fingerprint_value(inner):
    match = _SHA256_TOKEN_RE.search(inner or "")
    if not match:
        return None, None
    token = match.group("token").strip()
    if FINGERPRINT_RE.match(token):
        return token, token
    return None, token


def _find_close_paren(text, start):
    """Find the matching close of the parenthetical starting at ``start``."""
    depth = 1
    index = start
    length = len(text)
    while index < length and depth > 0:
        char = text[index]
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth -= 1
            if depth == 0:
                return index
        if index - start > 600:
            return -1
        index += 1
    return -1


def parse_citations(text, own_id=None):
    """Parse citation grammars and token-level violations in one row text.

    Returns ``{"references": [...], "issues": [...]}``.  Valid references carry
    ``kind`` (``numbered`` / ``unnumbered`` / ``object``), ``target``,
    ``path``, ``fingerprint`` and ``offset``.  Issues carry ``reason``
    (``bare_id`` / ``incomplete_fingerprint``), ``target``, ``path``,
    ``fingerprint`` (only for a complete 64-hex token), ``token`` and
    ``offset``.
    """
    text = str(text or "")
    mask = [False] * len(text)
    for regex in (_CODE_SPAN_RE, _REFS_SPAN_RE):
        for match in regex.finditer(text):
            _mask_ranges(mask, match.start(), match.end())

    references = []
    issues = []
    masked_spans = []

    def add_issue(reason, target, offset, path=None, fingerprint=None,
                  token=None):
        issues.append({
            "reason": reason,
            "target": target,
            "path": path,
            "fingerprint": fingerprint,
            "token": token,
            "offset": offset,
        })

    # 1. Valid numbered references.
    for match in _NUMBERED_REF_RE.finditer(text):
        if _span_masked(mask, match.start(), match.end()):
            continue
        _mask_ranges(mask, match.start(), match.end())
        masked_spans.append((match.start(), match.end()))
        target = match.group("id")
        if own_id is not None and target == own_id:
            continue
        references.append({
            "kind": "numbered",
            "target": target,
            "path": _strip_path_cell(match.group("path")),
            "fingerprint": match.group("fingerprint"),
            "offset": match.start(),
        })

    # 2. Valid immutable-object references.
    for match in _OBJECT_REF_RE.finditer(text):
        if _span_masked(mask, match.start(), match.end()):
            continue
        _mask_ranges(mask, match.start(), match.end())
        masked_spans.append((match.start(), match.end()))
        path = _strip_path_cell(match.group("path"))
        references.append({
            "kind": "object",
            "target": path,
            "path": path,
            "fingerprint": match.group("fingerprint"),
            "offset": match.start(),
        })

    # 3. Valid unnumbered line references.
    for match in _UNNUMBERED_REF_RE.finditer(text):
        if _span_masked(mask, match.start(), match.end()):
            continue
        _mask_ranges(mask, match.start(), match.end())
        masked_spans.append((match.start(), match.end()))
        path = _strip_path_cell(match.group("path"))
        references.append({
            "kind": "unnumbered",
            "target": path,
            "path": path,
            "fingerprint": match.group("fingerprint"),
            "offset": match.start(),
        })

    # 4. Malformed numbered references (incomplete fingerprint) and bare ids.
    for match in _ID_PAREN_RE.finditer(text):
        if _span_masked(mask, match.start(), match.end()):
            continue
        target = match.group("id")
        if own_id is not None and target == own_id:
            _mask_ranges(mask, match.start(), match.end())
            continue
        # DEC-713: non-record tokens (SHA-256/UTF-8/K-1/...) are not record
        # citations; do not report their parenthetical as a malformed ref.
        if not is_record_id_token(target):
            continue
        inner_start = match.end()
        close_index = _find_close_paren(text, inner_start)
        if close_index < 0:
            continue
        inner = text[inner_start:close_index]
        if re.search(r"sha256", inner, re.IGNORECASE):
            fingerprint, token = _fingerprint_value(inner)
            add_issue(
                "incomplete_fingerprint", target, match.start(),
                fingerprint=fingerprint, token=token)
            _mask_ranges(mask, match.start(), close_index + 1)
            masked_spans.append((match.start(), close_index + 1))
        else:
            add_issue("bare_id", target, match.start())
            _mask_ranges(mask, match.start(), close_index + 1)

    # 5. Malformed unnumbered / immutable references.
    for regex in (_INVALID_UNNUMBERED_RE, _INVALID_OBJECT_RE):
        for match in regex.finditer(text):
            if _span_masked(mask, match.start(), match.end()):
                continue
            token = match.group("token").strip()
            if FINGERPRINT_RE.match(token):
                continue
            path = _strip_path_cell(match.group("path"))
            add_issue(
                "incomplete_fingerprint", path, match.start(), path=path,
                token=token)
            _mask_ranges(mask, match.start(), match.end())
            masked_spans.append((match.start(), match.end()))

    # 6. Remaining bare id tokens.
    for match in index_corpus.ID_TOKEN_RE.finditer(text):
        if _span_masked(mask, match.start(), match.end()):
            continue
        target = match.group(1)
        if own_id is not None and target == own_id:
            continue
        if not is_record_id_token(target):
            continue
        add_issue("bare_id", target, match.start())

    references.sort(key=lambda item: item["offset"])
    issues.sort(key=lambda item: item["offset"])
    return {"references": references, "issues": issues}


# ── path safety and read-only validation ────────────────────────────────────


def normalize_rel_path(raw):
    """Normalize a citation path relative to the governance root.

    Returns ``(segments, None)`` or ``((), 'path_rejected')``.  Absolute
    POSIX/Windows paths, UNC paths, drive letters, ``..`` segments and
    colon-bearing paths are rejected.
    """
    text = _strip_path_cell(raw)
    if not text:
        return (), "path_rejected"
    text = text.replace("\\", "/")
    if text.startswith("/") or text.startswith("~"):
        return (), "path_rejected"
    if re.match(r"^[A-Za-z]:", text):
        return (), "path_rejected"
    if ":" in text or "\x00" in text:
        return (), "path_rejected"
    parts = text.split("/")
    if any(part == ".." or part == "" for part in parts):
        return (), "path_rejected"
    parts = [part for part in parts if part != "."]
    if parts and parts[0] == ".governance":
        parts = parts[1:]
    if not parts:
        return (), "path_rejected"
    return tuple(parts), None


def _is_symlink_or_reparse(st):
    if stat.S_ISLNK(st.st_mode):
        return True
    attributes = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse)


def safe_governance_path(governance_root, rel_path):
    """Resolve ``rel_path`` strictly inside ``governance_root``.

    Returns ``(full_path, None)`` for an existing regular file, or
    ``(None, 'path_rejected' | 'path_not_found')``.  Every existing path
    component is checked for symlink / Windows reparse points and the resolved
    path must stay under the resolved governance root.
    """
    parts, reason = normalize_rel_path(rel_path)
    if reason:
        return None, reason
    root_abs = os.path.abspath(str(governance_root))
    root_real = os.path.realpath(root_abs)
    current = root_abs
    for part in parts:
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return None, "path_not_found"
        except OSError:
            return None, "path_not_found"
        if _is_symlink_or_reparse(st):
            return None, "path_rejected"
    try:
        candidate_real = os.path.realpath(current)
        root_key = os.path.normcase(root_real)
        candidate_key = os.path.normcase(candidate_real)
        common = os.path.commonpath([root_key, candidate_key])
    except (OSError, ValueError):
        return None, "path_rejected"
    if common != root_key:
        return None, "path_rejected"
    if not os.path.isfile(current):
        return None, "path_not_found"
    return current, None


def is_indexed_ledger_path(rel_path):
    """True when the path names an in-scope ledger file (hot four + archive)."""
    parts, reason = normalize_rel_path(rel_path)
    if reason:
        return False
    if len(parts) == 1 and parts[0] in index_corpus.HOT_FILES:
        return True
    if len(parts) >= 2 and parts[0] == "archive" and parts[-1].endswith(".md"):
        rel = "/".join(parts)
        if rel == index_corpus.ARCHIVE_INDEX_REL:
            return False
        if index_corpus.ARCHIVE_EXCLUDED_DIR in parts:
            return False
        return True
    return False


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def line_fingerprints(path):
    """Line-text SHA-256 set with the same normalization as index_corpus."""
    with open(path, "rb") as handle:
        raw = handle.read()
    text = index_corpus.normalize_newlines(raw.decode("utf-8", "replace"))
    return set(index_corpus.sha256_text(line) for line in text.split("\n"))


def numbering_scope_files(governance_root):
    """Files whose parsed rows can define numbered records (G5-D2-2)."""
    files = []
    for rel in index_corpus.corpus_files(governance_root):
        if rel in index_corpus.HOT_FILES:
            files.append(rel)
        elif rel.startswith("archive/") and rel.endswith(".md"):
            files.append(rel)
    return files


def load_ledger_index(governance_root):
    """Parse hot + archive rows once and expose id/hash lookups."""
    rows = index_corpus.parse_corpus(
        governance_root, numbering_scope_files(governance_root))
    by_id = {}
    row_hashes = set()
    for row in rows:
        row_id = row.get("id")
        sha256 = row.get("row_sha256")
        if row_id:
            by_id.setdefault(row_id, set()).add(sha256)
        if sha256:
            row_hashes.add(sha256)
    return {"rows": rows, "by_id": by_id, "row_hashes": row_hashes}


def validate_reference(reference, governance_root, ledger_index):
    """Validate one parsed reference.  Returns ``(ok, reason_or_None)``."""
    kind = reference.get("kind")
    fingerprint = reference.get("fingerprint")
    if kind == "numbered":
        target = reference.get("target")
        hashes = ledger_index.get("by_id", {}).get(target)
        if not hashes:
            return False, "id_not_found"
        if fingerprint in hashes:
            return True, None
        return False, "row_sha256_mismatch"
    path = reference.get("path") or reference.get("target")
    parts, path_problem = normalize_rel_path(path)
    if path_problem:
        return False, "path_rejected"
    if kind == "unnumbered" and is_indexed_ledger_path(path):
        if fingerprint in ledger_index.get("row_hashes", set()):
            return True, None
        return False, "row_sha256_not_found"
    full, status = safe_governance_path(governance_root, path)
    if status == "path_rejected":
        return False, "path_rejected"
    if status == "path_not_found":
        if kind == "object":
            return False, "object_missing"
        return False, "path_not_found"
    if kind == "object":
        try:
            actual = sha256_file(full)
        except OSError:
            return False, "object_missing"
        if actual == fingerprint:
            return True, None
        return False, "object_hash_mismatch"
    try:
        hashes = line_fingerprints(full)
    except OSError:
        return False, "path_not_found"
    if fingerprint in hashes:
        return True, None
    return False, "row_sha256_not_found"
