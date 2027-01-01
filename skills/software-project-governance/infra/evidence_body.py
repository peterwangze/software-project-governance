"""D11a external evidence body helper (FEAT-148 / 0.105.0).

One shared read/write/verify helper for the evidence body externalization
defined by the governance-records evolution design §7.1 (D11a):

  * a machine EVD row whose single field body exceeds the **field
    threshold** (1,024 UTF-8 bytes) moves that field's full body into
    ``.governance/materials/<task>/artifacts/<operation_id>.json``; a row
    still over the **row threshold** (2,048 bytes) after that continues to
    externalize the remaining in-row fields (largest first) into the SAME
    file.  Multiple fields of one row share one file keyed by field name;
  * the row keeps a pointer relative to the governance root (``.governance/``)
    plus the whole-file SHA-256 (immutable-object fingerprint) and a
    short first-sentence summary (<= 200 bytes);
  * write order is "body file written and re-read/verified -> hot row
    (pointer + fingerprint) -> receipt" (the writer owns the sequence);
  * readers resolve the full body through this helper; a missing body or a
    fingerprint mismatch is reported explicitly, never silently downgraded
    to the inline summary;
  * old-version-read anchors stay in the hot row during the coexistence
    period: ``目标对齐：`` / ``用户影响：`` passages in the description cell,
    the ``事实依据：`` label plus the machine marker in the basis cell, and
    the K5 ``path-switch evidence:`` marker.

Stdlib only, Python 3.9 compatible, no module-level imports of the engine.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

#: D0-calibrated thresholds (FEAT-143 threshold-calibration.json): a field
#: body over 1,024 B is externalized; after externalization the hot row must
#: not exceed 2,048 B (the largest remaining in-row body is externalized
#: until it fits).
FIELD_THRESHOLD_BYTES = 1024
ROW_THRESHOLD_BYTES = 2048
#: First-sentence summary kept inline (<= 200 UTF-8 bytes).
SUMMARY_MAX_BYTES = 200

MATERIALS_DIRNAME = "materials"
ARTIFACTS_DIRNAME = "artifacts"

#: Field names usable as externalized keys (evidence row columns).
EXTERNALIZED_FIELDS = ("description", "basis")
#: Evidence row column index for each externalizable field.
FIELD_COLUMN_INDEX = {"description": 3, "basis": 4}

#: Cross-process rollback switch (D11a rollback boundary: the writer falls
#: back to inline bodies when this env var is set to a truthy value).
EXTERNALIZATION_SWITCH_ENV = "GOVERNANCE_EVIDENCE_BODY_INLINE"

#: Pointer grammar — the relative path is rooted at the governance dir
#: (``.governance/``); the fingerprint is the whole-file SHA-256.
POINTER_RE = re.compile(
    r"(?P<path>materials/[A-Za-z0-9][A-Za-z0-9_.-]*/artifacts/"
    r"[A-Za-z0-9][A-Za-z0-9_.-]*\.json)"
    r"\s*[（(]\s*sha256\s*[:：=]?\s*(?P<sha256>[0-9a-f]{64})\s*[）)]"
)

#: The K5 path-switch marker (written into the basis cell by the writer).
_PATH_SWITCH_MARKER_RE = re.compile(
    r"path-switch evidence: .*?(?=\s*（机器写入：|$)")
#: The trailing machine provenance marker (must end the basis cell).
_MACHINE_MARKER_TAIL_RE = re.compile(
    r"(（机器写入：governance-store evidence-append [^）]*）)\s*$")

_GOAL_PASSAGE_RE = re.compile(
    r"目标对齐[:：]\s*(.+?)(?=\s*(?:用户影响[:：]|范围[:：]|依赖[:：]|"
    r"架构影响[:：]|结构化事实[:：]|```|$))", re.S)
_IMPACT_PASSAGE_RE = re.compile(
    r"用户影响[:：](.+?)(?=\s*(?:目标对齐[:：]|范围[:：]|依赖[:：]|"
    r"架构影响[:：]|结构化事实[:：]|```|$))", re.S)

_SUMMARY_CUT_RE = re.compile(
    r"目标对齐[:：]|用户影响[:：]|事实依据[:：]|结构化事实[:：]|"
    r"path-switch evidence:|```|\n|\r")

_LEADING_FIELD_LABEL_RE = re.compile(
    r"^(?:目标对齐|用户影响|事实依据|结构化事实)\s*[:：]\s*")


class RowTooLongError(ValueError):
    """Fail-closed refusal: the hot row stays over the row threshold.

    Raised by :func:`plan_externalization` after every externalizable field
    has been moved out and the rendered hot row still exceeds
    ``ROW_THRESHOLD_BYTES`` (the old-version-read anchors/markers and the
    remaining in-row cells cannot be shortened without breaking coexistence).
    """

    def __init__(self, hot_row_bytes, row_threshold, fields=()):
        self.hot_row_bytes = int(hot_row_bytes)
        self.row_threshold = int(row_threshold)
        self.fields = tuple(fields)
        super().__init__(
            "hot evidence row is %d bytes after externalizing %s — still "
            "over the %d-byte row threshold; refusing instead of silently "
            "writing an oversized row (shorten the non-externalizable "
            "anchors/columns or split the evidence)"
            % (self.hot_row_bytes, list(self.fields), self.row_threshold))


def externalization_enabled():
    """True unless the D11a rollback switch forces inline bodies."""
    value = str(os.environ.get(EXTERNALIZATION_SWITCH_ENV, "")).strip()
    return value.lower() not in ("1", "true", "yes", "on")


def utf8_len(text):
    return len(str(text or "").encode("utf-8"))


def _truncate_utf8(text, max_bytes):
    """Truncate *text* to at most *max_bytes* UTF-8 bytes (char boundary)."""
    raw = str(text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return str(text or "")
    cut = raw[:max_bytes]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return ""


def artifact_relative_path(task_id, operation_id):
    """Governance-root-relative artifact path (``materials/<task>/artifacts/<op>.json``)."""
    return "%s/%s/%s/%s.json" % (
        MATERIALS_DIRNAME, task_id, ARTIFACTS_DIRNAME, operation_id)


def artifact_absolute_path(governance_dir, relative_path):
    """Resolve a pointer path under *governance_dir* (rejects escapes)."""
    root = os.path.abspath(str(governance_dir))
    target = os.path.abspath(os.path.join(root, *str(relative_path).split("/")))
    if target != root and not target.startswith(root + os.sep):
        raise ValueError("pointer path escapes the governance root: %s"
                         % relative_path)
    return target


def pointer_phrase(relative_path, sha256):
    return "正文见 %s（sha256 %s）" % (relative_path, sha256)


def canonical_payload_bytes(payload):
    """Canonical JSON serialization (sorted keys, compact, LF-terminated)."""
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def find_pointers(text):
    """All external-body pointers in *text* (list of dicts)."""
    found = []
    for match in POINTER_RE.finditer(str(text or "")):
        found.append({
            "path": match.group("path"),
            "sha256": match.group("sha256"),
            "start": match.start(),
            "end": match.end(),
        })
    return found


def find_pointer(text):
    pointers = find_pointers(text)
    return pointers[0] if pointers else None


def _sanitize_summary_text(text):
    # A summary must stay a single Markdown table cell.
    return (str(text or "").replace("|", "｜")
            .replace("\r", " ").replace("\n", " ")).strip()


def _strip_leading_field_label(text):
    """Strip leading 目标对齐/用户影响/事实依据/结构化事实 labels (repeat)."""
    current = str(text or "").strip()
    while True:
        match = _LEADING_FIELD_LABEL_RE.match(current)
        if match is None:
            return current
        rest = current[match.end():].strip()
        if not rest:
            return current
        current = rest


def summary_text(text, *, max_bytes=SUMMARY_MAX_BYTES):
    """First-sentence summary kept inline (<= max_bytes UTF-8 bytes).

    Non-empty whenever the source text has any non-whitespace content: the
    first sentence of the field body (after stripping its leading field
    label) is used; a long sentence is truncated at a UTF-8 character
    boundary to *max_bytes*.  Structured-fact/code-fence bodies fall back to
    a truncated leading excerpt rather than an empty string.
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    body = _strip_leading_field_label(raw)
    cut = _SUMMARY_CUT_RE.search(body)
    head = (body[:cut.start()] if cut else body).strip()
    if not head:
        head = _strip_leading_field_label(raw)
    # First sentence: stop at a Chinese/English sentence terminator.
    sentence = re.split(r"(?<=[。！？!?])", head, maxsplit=1)[0].strip()
    sentence = sentence.rstrip("；;，, ")
    if not sentence:
        sentence = head
    # Prefer the first clause when it is already a meaningful summary
    # (keeps the hot row compact; <= SUMMARY_MAX_BYTES remains the cap).
    _clause_positions = [sentence.find(_sep)
                         for _sep in ("；", ";", "：", ":")]
    _clause_positions = [pos for pos in _clause_positions if pos >= 0]
    if _clause_positions:
        _clause = sentence[:min(_clause_positions)].strip()
        if _clause and utf8_len(_clause) >= 12:
            sentence = _clause
    cleaned = _sanitize_summary_text(sentence)
    if not cleaned:
        cleaned = _sanitize_summary_text(_strip_leading_field_label(raw))
    if not cleaned:
        cleaned = _sanitize_summary_text(raw)
    if not cleaned:
        return ""
    if utf8_len(cleaned) > max_bytes:
        cleaned = _truncate_utf8(cleaned, max_bytes).rstrip()
    return cleaned


_MIGRATION_SUBFIELD_END_RE = re.compile(
    r"迁移指南\s*=\s*[^,，;；。]*(?:（[^）]*）|\([^)]*\))?")


def _compact_impact_anchor(impact):
    """Keep the 用户影响 passage through its 迁移指南 sub-field only.

    Old-version Check 17 reads the four sub-fields from the hot row; trailing
    prose after them belongs to the externalized body, not the anchor.
    """
    text = str(impact or "").strip()
    if not text:
        return ""
    match = _MIGRATION_SUBFIELD_END_RE.search(text)
    if match is None:
        return text
    return text[:match.end()].rstrip("；;，, ") + "。"


def split_description(text):
    """Return ``(goal_anchor, impact_anchor, rest_text)`` for a description cell.

    The anchor passages are kept verbatim (old-version Check 16/17 read
    them from the hot row during coexistence); *rest_text* is the remaining
    body used for the summary.
    """
    original = str(text or "")
    goal_match = _GOAL_PASSAGE_RE.search(original)
    impact_match = _IMPACT_PASSAGE_RE.search(original)
    goal = goal_match.group(0).strip() if goal_match else ""
    impact = _compact_impact_anchor(
        impact_match.group(0).strip() if impact_match else "")
    spans = sorted(
        (m.span() for m in (goal_match, impact_match) if m is not None),
        reverse=True)
    rest = original
    for start, end in spans:
        rest = rest[:start] + " " + rest[end:]
    return goal, impact, rest.strip()


def _split_basis_cell(basis_cell):
    """Return ``(label, body_without_marker, path_marker, machine_marker)``."""
    original = str(basis_cell or "").strip()
    machine_match = _MACHINE_MARKER_TAIL_RE.search(original)
    machine_marker = machine_match.group(1) if machine_match else ""
    body = original
    if machine_match is not None:
        body = original[:machine_match.start()].rstrip()
    path_match = _PATH_SWITCH_MARKER_RE.search(body)
    path_marker = path_match.group(0).strip() if path_match else ""
    if path_match is not None:
        body = (body[:path_match.start()] + " "
                + body[path_match.end():]).strip()
    label_match = re.match(r"^事实依据[:：]\s*", body)
    label = label_match.group(0).strip() if label_match else "事实依据："
    if label_match is not None:
        body = body[label_match.end():].strip()
    return label, body, path_marker, machine_marker


def hot_description_cell(original_cell, relative_path, sha256, *,
                         include_pointer=True):
    """Hot description cell: summary + optional pointer + old-version anchors.

    The row carries ONE pointer in total (design §7.1: "行内只有一个指针");
    when both fields are externalized the pointer rides this cell and the
    basis cell keeps its label/summary/markers without a second pointer.
    """
    goal, impact, _rest = split_description(original_cell)
    summary = summary_text(original_cell)
    parts = [summary]
    if include_pointer:
        parts.append(pointer_phrase(relative_path, sha256))
    parts.extend([goal, impact])
    return "；".join(part for part in parts if part)


def hot_basis_cell(original_cell, relative_path, sha256, *,
                   include_pointer=True):
    """Hot basis cell: 事实依据 label + summary/optional pointer + markers."""
    label, body, path_marker, machine_marker = _split_basis_cell(original_cell)
    summary = summary_text(body or original_cell)
    parts = [summary]
    if include_pointer:
        parts.append(pointer_phrase(relative_path, sha256))
    parts.append(path_marker)
    hot = label + "；".join(part for part in parts if part)
    if machine_marker:
        hot = (hot + " " + machine_marker).strip()
    return hot


def render_hot_cells(cells, selected_fields, *, task_id, operation_id):
    """Build the payload + hot cells for *selected_fields* (in ``cells``).

    Returns ``(payload, hot_cells, relative_path, payload_bytes, sha256)``.
    """
    payload = {}
    for field in selected_fields:
        payload[field] = str(cells[FIELD_COLUMN_INDEX[field]])
    data = canonical_payload_bytes(payload)
    digest = sha256_bytes(data)
    relative_path = artifact_relative_path(task_id, operation_id)
    hot = list(cells)
    # Single pointer per row: description owns it when description is
    # externalized; otherwise the basis cell carries it.
    pointer_field = ("description" if "description" in selected_fields
                     else ("basis" if "basis" in selected_fields else None))
    if "description" in selected_fields:
        hot[FIELD_COLUMN_INDEX["description"]] = hot_description_cell(
            cells[FIELD_COLUMN_INDEX["description"]], relative_path, digest,
            include_pointer=(pointer_field == "description"))
    if "basis" in selected_fields:
        hot[FIELD_COLUMN_INDEX["basis"]] = hot_basis_cell(
            cells[FIELD_COLUMN_INDEX["basis"]], relative_path, digest,
            include_pointer=(pointer_field == "basis"))
    return payload, hot, relative_path, data, digest


def plan_externalization(cells, *, task_id, operation_id, render_row,
                         field_threshold=FIELD_THRESHOLD_BYTES,
                         row_threshold=ROW_THRESHOLD_BYTES):
    """Decide which fields to externalize for one 10-cell evidence row.

    ``render_row`` is the writer's row renderer (``_render_row``) — it is
    used to measure the post-externalization row in UTF-8 bytes.  Returns
    ``None`` when nothing is externalized, otherwise a plan dict carrying
    the payload, hot cells, pointer path/fingerprint and measurements.

    Row threshold is fail-closed: after every externalizable field has been
    considered, a hot row still over ``row_threshold`` raises
    :class:`RowTooLongError` instead of returning an oversized plan.  The
    writer refuses the append before writing any artifact/row/receipt.
    """
    if not externalization_enabled():
        return None
    original = list(cells)
    selected = []
    for field in EXTERNALIZED_FIELDS:
        if utf8_len(original[FIELD_COLUMN_INDEX[field]]) > field_threshold:
            selected.append(field)
    original_bytes = utf8_len(render_row(original))
    if not selected and original_bytes <= row_threshold:
        return None
    remaining = [field for field in EXTERNALIZED_FIELDS
                 if field not in selected]
    remaining.sort(
        key=lambda field: utf8_len(original[FIELD_COLUMN_INDEX[field]]),
        reverse=True)

    def _build(fields):
        payload, hot, relative_path, data, digest = render_hot_cells(
            original, fields, task_id=task_id, operation_id=operation_id)
        return {
            "fields": sorted(fields),
            "payload": payload,
            "hot_cells": hot,
            "relative_path": relative_path,
            "payload_bytes": data,
            "sha256": digest,
            "payload_size": len(data),
            "hot_row_bytes": utf8_len(render_row(hot)),
        }

    plan = _build(selected) if selected else None
    current_bytes = (plan["hot_row_bytes"] if plan is not None
                     else original_bytes)
    if plan is not None and current_bytes <= row_threshold:
        return plan
    # Row still too long: externalize the largest remaining in-row field,
    # one at a time, until the hot row fits or no candidate remains.  A
    # candidate is only taken when it actually shrinks the row (break-even:
    # a tiny field replaced by summary+pointer+anchors would grow the row).
    for field in remaining:
        trial_fields = selected + [field]
        trial = _build(trial_fields)
        if trial["hot_row_bytes"] < current_bytes:
            selected = trial_fields
            plan = trial
            current_bytes = trial["hot_row_bytes"]
            if current_bytes <= row_threshold:
                return plan
    if plan is not None:
        if current_bytes <= row_threshold:
            return plan
        raise RowTooLongError(current_bytes, row_threshold, plan["fields"])
    if original_bytes > row_threshold:
        raise RowTooLongError(original_bytes, row_threshold, [])
    return None


# ── read / verify side ─────────────────────────────────────────────────────


def read_external_body(governance_dir, pointer):
    """Read + verify one external body file against its pointer fingerprint."""
    relative_path = pointer.get("path") if isinstance(pointer, dict) else None
    expected = pointer.get("sha256") if isinstance(pointer, dict) else None
    if not relative_path or not expected:
        return {"status": "invalid", "detail": "pointer lacks path/sha256"}
    try:
        target = artifact_absolute_path(governance_dir, relative_path)
    except ValueError as exc:
        return {"status": "invalid", "detail": str(exc),
                "path": relative_path, "expected_sha256": expected}
    if not os.path.isfile(target):
        return {"status": "missing", "path": relative_path,
                "expected_sha256": expected,
                "detail": "artifact file not found: %s" % relative_path}
    try:
        with open(target, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        return {"status": "unreadable", "path": relative_path,
                "expected_sha256": expected, "detail": str(exc)}
    actual = sha256_bytes(data)
    if actual != expected:
        return {"status": "fingerprint_mismatch", "path": relative_path,
                "expected_sha256": expected, "actual_sha256": actual,
                "detail": "sha256 mismatch: expected %s, got %s"
                          % (expected, actual)}
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return {"status": "invalid_json", "path": relative_path,
                "expected_sha256": expected, "actual_sha256": actual,
                "detail": str(exc)}
    if not isinstance(payload, dict):
        return {"status": "invalid_json", "path": relative_path,
                "expected_sha256": expected, "actual_sha256": actual,
                "detail": "artifact root must be a JSON object"}
    return {"status": "ok", "path": relative_path,
            "expected_sha256": expected, "actual_sha256": actual,
            "bytes": len(data), "payload": payload}


def resolve_cell_body(governance_dir, cell_text, field_name):
    """Resolve one cell: inline text or the external body for *field_name*.

    ``field_name`` is the payload key (``description`` or ``basis``).
    Returns ``{"status": "inline"|"ok"|"missing"|..., "text": ..., ...}``.
    A non-ok external status keeps ``text`` = the hot cell text (callers
    MUST surface the issue through :func:`issue_text`, never silently use
    the summary as the body).
    """
    original = str(cell_text or "")
    pointer = find_pointer(original)
    if pointer is None:
        return {"status": "inline", "text": original}
    body = read_external_body(governance_dir, pointer)
    if body["status"] != "ok":
        result = dict(body)
        result["text"] = original
        result["field"] = field_name
        return result
    payload = body["payload"]
    value = payload.get(field_name)
    if not isinstance(value, str):
        result = {
            "status": "missing_key", "path": pointer["path"],
            "expected_sha256": pointer["sha256"],
            "field": field_name, "text": original,
            "detail": "artifact lacks field %r" % field_name,
        }
        return result
    return {"status": "ok", "text": value, "path": pointer["path"],
            "sha256": pointer["sha256"], "field": field_name}


def issue_text(result):
    """Human-readable explicit 'body missing' disclosure for one result."""
    status = (result or {}).get("status")
    if status in ("inline", "ok", None):
        return ""
    field = (result or {}).get("field") or "?"
    path = (result or {}).get("path") or "?"
    return ("外置正文缺失（%s）：%s（%s）"
            % (status, path, (result or {}).get("detail") or ""))


def resolve_row_fields(description, fact_basis, governance_dir):
    """Resolve description/basis cells of one evidence row (single pointer).

    A row carries ONE pointer (in the description cell when description is
    externalized, otherwise in the basis cell); the payload stores every
    externalized field under its field name.  The pointer is located across
    both cells and read once, so both fields resolve from the same artifact.

    Returns ``{"description": text, "fact_basis": text, "issues": [...],
    "external": [...]}``.  On a missing/mismatched body the hot cell text is
    returned as a fallback AND an issue is recorded (deduplicated per unique
    pointer) so every check can report the missing body explicitly.
    """
    cells = {
        "description": str(description or ""),
        "basis": str(fact_basis or ""),
    }
    unique = []
    seen = set()
    for field in ("description", "basis"):
        for pointer in find_pointers(cells[field]):
            key = (pointer["path"], pointer["sha256"])
            if key in seen:
                continue
            seen.add(key)
            unique.append((field, pointer))
    payloads = []
    issues = []
    external = []
    for field, pointer in unique:
        body = read_external_body(governance_dir, pointer)
        status = body.get("status")
        if status == "ok":
            payloads.append((field, body.get("payload") or {}))
            external.append({"field": field, "status": "ok",
                             "path": pointer["path"],
                             "sha256": pointer["sha256"]})
            continue
        result = dict(body)
        result["field"] = field
        issues.append({
            "field": field,
            "status": status,
            "path": result.get("path"),
            "expected_sha256": result.get("expected_sha256"),
            "actual_sha256": result.get("actual_sha256"),
            "detail": result.get("detail"),
            "text": issue_text(result),
        })
        external.append({"field": field, "status": status,
                         "path": result.get("path"),
                         "sha256": pointer["sha256"]})
    resolved = {}
    for field in ("description", "basis"):
        value = cells[field]
        same = [(pf, payload) for pf, payload in payloads if pf == field]
        chosen = None
        if same:
            payload = same[0][1]
            if isinstance(payload.get(field), str):
                chosen = payload[field]
            else:
                pointer = next(p for pf, p in unique if pf == field)
                result = {
                    "status": "missing_key", "path": pointer["path"],
                    "expected_sha256": pointer["sha256"],
                    "field": field,
                    "detail": "artifact lacks field %r" % field,
                }
                issues.append({
                    "field": field, "status": "missing_key",
                    "path": pointer["path"],
                    "expected_sha256": pointer["sha256"],
                    "detail": result["detail"],
                    "text": issue_text(result),
                })
        else:
            for _pf, payload in payloads:
                if isinstance(payload.get(field), str):
                    chosen = payload[field]
                    break
        if isinstance(chosen, str):
            value = chosen
        resolved[field] = value
    return {
        "description": resolved["description"],
        "fact_basis": resolved["basis"],
        "issues": issues,
        "external": external,
    }


def is_external_artifact_path(path):
    """True for ``<governance>/materials/<task>/artifacts/...`` paths."""
    normalized = str(path or "").replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    for index, part in enumerate(parts):
        if part != "materials":
            continue
        if (index + 3 < len(parts)
                and parts[index + 2] == "artifacts"
                and parts[index + 3]):
            return True
    return False


def expand_lines(text, governance_dir):
    """Resolve every pointer in *text* and append the bodies to its line.

    The commit-msg hook feeds evidence rows to the fact-grounding scans as
    lines; an externalized body must be scanned too, and a missing body must
    block explicitly.  Returns ``(expanded_lines, issues)``.
    """
    expanded = []
    issues = []
    for line in str(text or "").splitlines():
        pointers = find_pointers(line)
        if not pointers:
            expanded.append(line)
            continue
        extra = []
        seen = set()
        for pointer in pointers:
            key = (pointer.get("path"), pointer.get("sha256"))
            if key in seen:
                continue
            seen.add(key)
            body = read_external_body(governance_dir, pointer)
            if body["status"] != "ok":
                issues.append(body)
                continue
            for value in (body.get("payload") or {}).values():
                if isinstance(value, str) and value:
                    extra.append(value.replace("\r", " ").replace("\n", " "))
        expanded.append(line + ((" " + " ".join(extra)) if extra else ""))
    return expanded, issues


def artifact_files(governance_dir):
    """All external body files under ``materials/<task>/artifacts/``."""
    root = str(governance_dir)
    found = []
    materials = os.path.join(root, MATERIALS_DIRNAME)
    if not os.path.isdir(materials):
        return found
    try:
        names = sorted(os.listdir(materials))
    except OSError:
        return found
    for name in names:
        art_dir = os.path.join(materials, name, ARTIFACTS_DIRNAME)
        if not os.path.isdir(art_dir):
            continue
        try:
            files = sorted(os.listdir(art_dir))
        except OSError:
            continue
        for filename in files:
            if filename.endswith(".json"):
                found.append("%s/%s/%s/%s" % (
                    MATERIALS_DIRNAME, name, ARTIFACTS_DIRNAME, filename))
    return found


def backup_manifest_entries(governance_dir):
    """Relative paths a ledger backup manifest MUST include (D11a).

    The design §7.1 rule is "账本备份清单必须包含 artifacts/": external
    evidence bodies are the highest retention class and are not derivable
    from the ledger row.  This helper returns the governance-root-relative
    paths of the hot ledgers, archived ledgers/receipts and every external
    evidence body; D8's backup tooling consumes it (or mirrors the same
    ``materials/*/artifacts/`` inclusion rule).
    """
    root = os.path.abspath(str(governance_dir))
    entries = set()
    try:
        top_names = sorted(os.listdir(root))
    except OSError:
        top_names = []
    for name in top_names:
        path = os.path.join(root, name)
        if os.path.isfile(path):
            entries.add(name)
    archive = os.path.join(root, "archive")
    if os.path.isdir(archive):
        for dirpath, dirnames, filenames in os.walk(archive):
            dirnames.sort()
            for filename in sorted(filenames):
                full = os.path.join(dirpath, filename)
                rel = os.path.relpath(full, root).replace("\\", "/")
                if rel.endswith((".md", ".json", ".jsonl")):
                    entries.add(rel)
    entries.update(artifact_files(root))
    return sorted(entries)


def main(argv=None):
    import argparse
    import sys
    parser = argparse.ArgumentParser(
        description="D11a external evidence body helper (FEAT-148)")
    parser.add_argument("--expand-lines", action="store_true",
                        help="read evidence rows from stdin and append the "
                             "resolved external bodies to each line")
    parser.add_argument("--governance-dir", required=True,
                        help="governance directory (pointer root)")
    args = parser.parse_args(argv)
    if not args.expand_lines:
        parser.print_help()
        return 0
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    expanded, issues = expand_lines(text, args.governance_dir)
    sys.stdout.write("\n".join(expanded) + ("\n" if expanded else ""))
    if issues:
        for issue in issues:
            sys.stderr.write(issue_text(issue) + "\n")
        return 3
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
