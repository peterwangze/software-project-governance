"""D8 closeout cleanup and retention tooling (FEAT-154 / 0.105.0).

Design anchors (``docs/architecture/governance-records-evolution-design.md``):

* §7.2 retention mapping — machine-readable authority
  ``core/retention-mapping.json`` (loaded and validated here; unknown types
  fall back to the highest retention class).
* §7.6 cleanup & retention — automatic cleanup is limited to **this round's**
  registered temp paths and confirmed-merged round branch refs; hard
  exclusions are never touched; default is dry-run; discovery-scan files of
  unknown source are retained and reported, never deleted.
* §10.1 D8 / §10.4 procedure A — closeout register, closeout receipt, cleanup
  receipt and target comparison record; Check 46 consumes the same helpers.

CLI (wired through ``workflow_cli_operations.py`` / ``registry.py``)::

    verify_workflow.py closeout-cleanup [--project-root ROOT]
        [--register PATH] [--apply] [--receipt PATH] [--version VERSION]
        [--since ISO] [--check-pr] [--format json|text]

Default is a zero-write dry-run plan (no receipt, no deletion).  ``--apply``
requires a valid closeout register, deletes only registered non-hard-excluded
temp paths and confirmed-merged round branch refs, and writes the cleanup
receipt (default: sibling ``closeout-cleanup-receipt.json``; ``--receipt`` must
stay inside ``.governance/``).  The tool never deletes discovery-scan files or
hard-excluded paths; there is no silent-delete path for unknown-source files.

Stdlib only at import time, Python 3.9 compatible, no ``__main__`` entry
(like ``handoff_export.py``); the engine wires dispatch only.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys

REGISTER_SCHEMA_V1 = "closeout-register/1"
REGISTER_SCHEMA_V2 = "closeout-register/2"
REGISTER_SCHEMAS = (REGISTER_SCHEMA_V1, REGISTER_SCHEMA_V2)
RECEIPT_SCHEMA = "closeout-receipt/1"
CLEANUP_RECEIPT_SCHEMA = "closeout-cleanup-receipt/1"
PLAN_SCHEMA = "closeout-cleanup-plan/1"
TARGET_COMPARISON_SCHEMA = "closeout-target-comparison/1"
RETENTION_MAPPING_SCHEMA = "retention-mapping/1"

DEFAULT_REGISTER_NAME = "closeout-register.json"
DEFAULT_RECEIPT_NAME = "closeout-receipt.json"
DEFAULT_CLEANUP_RECEIPT_NAME = "closeout-cleanup-receipt.json"
#: D8 tooling takes over closeout from this version; earlier closeouts were
#: manual (design §10.4) and are not retro-judged by Check 46.
CLOSEOUT_EFFECTIVE_VERSION = "0.105.0"
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

#: Hard exclusions that are directories; kept as a fallback only — the
#: authoritative list is the retention mapping's ``hard_exclusions``.
_HARD_EXCLUSION_DIR_FALLBACK = (
    ".governance/materials",
    ".governance/incidents",
    ".governance/authority-ledger",
    ".governance/archive",
    ".governance/change-triage",
    ".governance/corrections",
    ".governance/review-evidence",
    ".governance/primary-review-evidence",
    ".governance/loop-evidence",
    ".governance/qa-artifacts",
    ".governance/review-snapshots",
    ".governance/review-artifacts",
    ".governance/review-authority",
    ".governance/reviews",
    ".governance/goal-bridge",
    ".governance/ledger-snapshots",
    "EarthOnlineGameMaster",
)


# ── small utilities ─────────────────────────────────────────────────────────


def _utc_now():
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_utc(text):
    """Parse an ISO-8601 timestamp (``Z`` or offset) into epoch seconds."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("empty timestamp")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def utc_from_timestamp(ts):
    if ts is None:
        return None
    return (
        datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json_atomic(path, payload):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp-%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _semver(value):
    parts = str(value or "").strip().split(".")
    if len(parts) != 3:
        return None
    try:
        return tuple(int(part) for part in parts)
    except ValueError:
        return None


def version_at_least(value, floor):
    left, right = _semver(value), _semver(floor)
    return left is not None and right is not None and left >= right


def _normalize_rel(value):
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _raw_path_alias(value):
    """Reject Windows trailing-dot/space segment aliases before stripping."""
    raw = str(value or "").replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    for part in raw.split("/"):
        if not part:
            continue
        if part in (".", ".."):
            continue
        if part != part.rstrip(" ."):
            return True
    return False


def _has_unsafe_parts(rel):
    if not rel or rel.startswith("/") or rel.startswith("//"):
        return True
    if "\x00" in rel or ":" in rel:
        return True
    for part in rel.split("/"):
        if part in ("", ".", ".."):
            return True
        # Windows strips trailing dots/spaces per component; treat such
        # aliases as unsafe rather than letting them resolve to another file.
        if part != part.rstrip(" ."):
            return True
    return False


def _is_link_like_path(path, st=None):
    """True for symlinks and Windows junctions/reparse points (any depth)."""
    if st is None:
        try:
            st = os.lstat(path)
        except OSError:
            return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attributes = getattr(st, "st_file_attributes", 0)
    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    return False


def safe_join(project_root, rel):
    """Resolve *rel* under *project_root* with symlink/reparse containment.

    Walks every existing component with ``lstat`` (rejecting symlinks and
    Windows junctions/reparse points), then checks the resolved real path
    stays inside the project root.  Windows trailing-dot/space aliases are
    rejected before normalization.
    """
    raw = str(rel or "")
    if "\x00" in raw or _raw_path_alias(raw):
        return None, "unsafe relative path: %r" % raw
    rel = _normalize_rel(raw)
    if _has_unsafe_parts(rel):
        return None, "unsafe relative path: %r" % rel
    root = os.path.abspath(str(project_root))
    root_real = os.path.realpath(root)
    parts = rel.split("/")
    current = root
    missing_at = None
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            missing_at = index
            break
        except OSError as exc:
            return None, "path unreadable: %s (%s)" % (rel, exc)
        if _is_link_like_path(current, st):
            return None, "symlink or reparse point rejected: %s" % rel
    if missing_at is None:
        full = current
        try:
            target_real = os.path.realpath(full)
        except OSError:
            return None, "path unreadable: %s" % rel
    else:
        full = os.path.join(root, *parts)
        parent = os.path.dirname(current)
        try:
            parent_real = os.path.realpath(parent)
        except OSError:
            parent_real = parent
        target_real = os.path.join(parent_real, *parts[missing_at:])
    try:
        root_key = os.path.normcase(root_real)
        target_key = os.path.normcase(target_real)
        if os.path.commonpath([root_key, target_key]) != root_key:
            return None, "path escapes project root: %s" % rel
    except ValueError:
        return None, "path escapes project root: %s" % rel
    return full, None


def resolve_governance_dir(root):
    text = str(root or "").strip()
    if not text:
        return ""
    candidate = os.path.abspath(text)
    nested = os.path.join(candidate, ".governance")
    if os.path.isdir(nested):
        return nested
    if (os.path.basename(candidate) == ".governance"
            or os.path.isfile(os.path.join(candidate, "plan-tracker.md"))
            or os.path.isfile(os.path.join(candidate, "evidence-log.md"))):
        return candidate
    return nested


def _rel_from_root(project_root, path):
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(project_root))
    except ValueError:
        return _normalize_rel(path)
    rel = rel.replace("\\", "/")
    return path if rel.startswith("..") else rel


# ── retention mapping (machine-readable authority) ──────────────────────────


def retention_mapping_path():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "core",
        "retention-mapping.json",
    )


def validate_retention_mapping(mapping):
    """Return a list of integrity issues (empty means valid)."""
    issues = []
    if not isinstance(mapping, dict):
        return ["retention mapping must be a JSON object"]
    if mapping.get("schema") != RETENTION_MAPPING_SCHEMA:
        issues.append("schema must be %r" % RETENTION_MAPPING_SCHEMA)
    rules = mapping.get("rules")
    if not isinstance(rules, dict):
        issues.append("rules must be an object")
    else:
        if rules.get("uncertain_policy") != "highest":
            issues.append("rules.uncertain_policy must be 'highest'")
        if rules.get("field_reduction_allowed") is not False:
            issues.append("rules.field_reduction_allowed must be false")
        if rules.get("destroy_allowed") is not False:
            issues.append("rules.destroy_allowed must be false")
        if "DEC-557" not in str(rules.get("archive_authorization", "")):
            issues.append("rules.archive_authorization must keep DEC-557 authorization")

    unlisted = mapping.get("unlisted_record_type")
    if not isinstance(unlisted, dict):
        issues.append("unlisted_record_type must be an object")
    else:
        if unlisted.get("failure_consequence") != "highest":
            issues.append("unlisted_record_type.failure_consequence must be 'highest'")
        if unlisted.get("never_destroy") is not True:
            issues.append("unlisted_record_type.never_destroy must be true")
        if unlisted.get("cleanup_eligible") is not False:
            issues.append("unlisted_record_type.cleanup_eligible must be false")
        if unlisted.get("archiveable") is not False:
            issues.append("unlisted_record_type.archiveable must be false")
        if not unlisted.get("required_fields"):
            issues.append("unlisted_record_type.required_fields must be non-empty")

    record_types = mapping.get("record_types")
    if not isinstance(record_types, list) or not record_types:
        issues.append("record_types must be a non-empty list")
        record_types = []
    seen_ids = set()
    for index, item in enumerate(record_types):
        label = "record_types[%d]" % index
        if not isinstance(item, dict):
            issues.append("%s must be an object" % label)
            continue
        rid = item.get("id")
        if not isinstance(rid, str) or not rid.strip():
            issues.append("%s.id must be a non-empty string" % label)
        elif rid in seen_ids:
            issues.append("duplicate record type id: %s" % rid)
        else:
            seen_ids.add(rid)
        for field in ("name", "failure_consequence", "earliest_archive_point",
                      "expiry_action"):
            if not isinstance(item.get(field), str) or not item.get(field, "").strip():
                issues.append("%s.%s must be a non-empty string" % (label, field))
        if not isinstance(item.get("required_fields"), list):
            issues.append("%s.required_fields must be a list" % label)
        if item.get("never_destroy") is not True and rid != "process-temp-file":
            issues.append("%s.never_destroy must be true (no record type is destroyed)" % label)
        if item.get("cleanup_eligible") is True and rid != "process-temp-file":
            issues.append("%s.cleanup_eligible may only be true for process-temp-file" % label)
        if rid != "process-temp-file" and not item.get("required_fields"):
            issues.append("%s.required_fields must not be reduced to empty" % label)
        if rid == "process-temp-file" and item.get("cleanup_eligible") is not True:
            issues.append("process-temp-file.cleanup_eligible must be true")
    for required_id in ("decision-record", "review-receipt", "completion-evidence",
                        "correction-record", "real-environment-trail", "task-row",
                        "risk-record", "navigation-snapshot", "runtime-projection",
                        "idempotency-receipt", "machine-observation",
                        "event-log-and-switchpoint-snapshot",
                        "external-evidence-body", "process-temp-file"):
        if required_id not in seen_ids:
            issues.append("missing required record type: %s" % required_id)

    hard = mapping.get("hard_exclusions")
    if not isinstance(hard, list) or not hard:
        issues.append("hard_exclusions must be a non-empty list")
        hard = []
    hard_ids = set()
    for index, item in enumerate(hard):
        label = "hard_exclusions[%d]" % index
        if not isinstance(item, dict):
            issues.append("%s must be an object" % label)
            continue
        hid = item.get("id")
        if not isinstance(hid, str) or not hid.strip():
            issues.append("%s.id must be a non-empty string" % label)
        else:
            hard_ids.add(hid)
        if item.get("cleanup_eligible") is not False:
            issues.append("%s.cleanup_eligible must be false" % label)
        if not isinstance(item.get("retention"), str) or not item.get("retention"):
            issues.append("%s.retention must be non-empty" % label)
        if not isinstance(item.get("basis"), str) or not item.get("basis"):
            issues.append("%s.basis must be non-empty" % label)

    append_only = mapping.get("append_only_ledgers")
    if not isinstance(append_only, list) or not append_only:
        issues.append("append_only_ledgers must be a non-empty list")
        append_only = []
    deferred_found = False
    for index, item in enumerate(append_only):
        label = "append_only_ledgers[%d]" % index
        if not isinstance(item, dict):
            issues.append("%s must be an object" % label)
            continue
        path = _normalize_rel(item.get("path"))
        if path == ".governance/.write-guard-deferred-ledger.jsonl":
            deferred_found = True
            if item.get("retention") != "keep-append-only":
                issues.append("write-guard deferred ledger retention must be keep-append-only")
            if item.get("append_only") is not True:
                issues.append("write-guard deferred ledger must be append_only=true")
            if item.get("cleanup_eligible") is not False:
                issues.append("write-guard deferred ledger cleanup_eligible must be false")
    if not deferred_found:
        issues.append("append_only_ledgers must include .governance/.write-guard-deferred-ledger.jsonl")
    if not any(
        ".governance/.write-guard-deferred-ledger.jsonl" in [
            _normalize_rel(pat) for pat in item.get("patterns", [])
        ]
        for item in hard if isinstance(item, dict)
    ):
        issues.append("hard_exclusions must include .governance/.write-guard-deferred-ledger.jsonl")

    styles = mapping.get("temp_file_styles")
    if not isinstance(styles, list) or not styles:
        issues.append("temp_file_styles must be a non-empty list")
    else:
        for index, item in enumerate(styles):
            if not isinstance(item, dict) or not item.get("id") or not item.get("patterns"):
                issues.append("temp_file_styles[%d] needs id and patterns" % index)
    return issues


def load_retention_mapping(path=None):
    target = path or retention_mapping_path()
    try:
        mapping = _read_json(target)
    except (OSError, ValueError) as exc:
        raise ValueError("retention mapping unreadable (%s): %s" % (target, exc))
    issues = validate_retention_mapping(mapping)
    if issues:
        raise ValueError("retention mapping invalid (%s): %s"
                         % (target, "; ".join(issues)))
    return mapping


def resolve_record_policy(record_type, mapping=None):
    """Resolve a record type; unlisted/uncertain types use the highest class."""
    mapping = mapping or load_retention_mapping()
    wanted = str(record_type or "").strip()
    for item in mapping.get("record_types", []):
        if wanted in (item.get("id"), item.get("name")):
            result = dict(item)
            result["resolved"] = "registered"
            result["requested_type"] = wanted
            return result
    result = dict(mapping.get("unlisted_record_type") or {})
    result["resolved"] = "unlisted_default_highest"
    result["requested_type"] = wanted
    return result


# ── hard exclusion / temp style predicates ──────────────────────────────────


def _review_report_paths(governance_dir, project_root=None):
    """§4.2 review report originals from authority-ledger review_recorded events."""
    found = set()
    events_path = os.path.join(governance_dir, "authority-ledger", "events.jsonl")
    if not os.path.isfile(events_path):
        return found
    try:
        with open(events_path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("kind") != "review_recorded":
                    continue
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                report_path = payload.get("report_path")
                if not isinstance(report_path, str) or not report_path.strip():
                    continue
                normalized = _normalize_rel(report_path)
                if os.path.isabs(report_path) and project_root:
                    normalized = _rel_from_root(project_root, report_path)
                found.add(normalized)
    except OSError:
        return found
    return found


def build_hard_exclusion_context(project_root, mapping=None):
    project_root = os.path.abspath(str(project_root))
    governance_dir = resolve_governance_dir(project_root)
    mapping = mapping or load_retention_mapping()
    return {
        "project_root": project_root,
        "governance_dir": governance_dir,
        "mapping": mapping,
        "review_report_paths": _review_report_paths(governance_dir, project_root),
    }


def _candidate_forms(rel_path, context=None):
    rel = _normalize_rel(rel_path)
    forms = [rel]
    if rel and not rel.startswith(".governance/"):
        forms.append(".governance/" + rel)
    if context and context.get("project_root"):
        root = context["project_root"]
        root_real = os.path.realpath(root)
        for form in list(forms):
            if not form or form.startswith("../") or "/../" in form:
                continue
            full = os.path.join(root, *form.split("/"))
            try:
                if os.path.lexists(full):
                    rel_real = os.path.relpath(
                        os.path.realpath(full), root_real).replace("\\", "/")
                    if rel_real != "." and not rel_real.startswith(".."):
                        forms.append(_normalize_rel(rel_real))
            except (OSError, ValueError):
                pass
    seen = set()
    result = []
    for form in forms:
        key = form.casefold()
        if key not in seen:
            seen.add(key)
            result.append(form)
    return result


def is_hard_excluded(rel_path, context=None, mapping=None):
    """True when *rel_path* is a §7.6 hard exclusion (never auto-clean).

    Path/pattern comparisons are case-insensitive (safe on Windows and
    conservative on POSIX), existing paths are also resolved via realpath,
    and any ``.governance/**`` path that is not a recognized temp style is
    refused by default (unlisted/uncertain -> highest retention, P3-4).
    """
    if context is not None:
        mapping = context.get("mapping") or load_retention_mapping()
        review_paths = context.get("review_report_paths") or set()
    else:
        mapping = mapping or load_retention_mapping()
        review_paths = set()
    forms = _candidate_forms(rel_path, context=context)
    form_keys = [form.casefold() for form in forms]
    for exclusion in mapping.get("hard_exclusions", []):
        if not isinstance(exclusion, dict):
            continue
        kind = exclusion.get("kind")
        if kind == "review_receipt_rule":
            base = os.path.basename(forms[0]).casefold() if forms else ""
            if "review" in base and "workorder" not in base:
                return True
            for form_key in form_keys:
                for report_path in review_paths:
                    report_key = _normalize_rel(report_path).casefold()
                    if (form_key == report_key
                            or form_key.endswith("/" + report_key)
                            or report_key.endswith("/" + form_key)):
                        return True
            continue
        if kind == "rule":
            # Rule-only exclusions (user files, non-current-round branches /
            # work dirs) are enforced by the cleanup scope, not by a path
            # predicate; registered current-round temp paths are the only
            # deletion candidates.
            continue
        patterns = exclusion.get("patterns") or []
        for pattern in patterns:
            pat_key = _normalize_rel(pattern).casefold()
            if kind == "exact_files":
                if any(form_key == pat_key for form_key in form_keys):
                    return True
            elif kind == "dir_prefix":
                if any(form_key == pat_key or form_key.startswith(pat_key + "/")
                       for form_key in form_keys):
                    return True
            elif kind == "glob":
                if any(fnmatch.fnmatchcase(form_key, pat_key)
                       for form_key in form_keys):
                    return True
            elif kind == "mixed":
                if any(form_key == pat_key
                       or form_key.startswith(pat_key + "/")
                       or fnmatch.fnmatchcase(form_key, pat_key)
                       for form_key in form_keys):
                    return True
    # P3-4: unlisted/uncertain governance state is highest retention.  Only
    # recognized temp-style paths under .governance/ may ever be registered
    # cleanup candidates; everything else is hard-excluded by default.
    rel_norm = _normalize_rel(rel_path)
    if (rel_norm.casefold() == ".governance"
            or rel_norm.casefold().startswith(".governance/")):
        if not is_temp_style_path(rel_norm, mapping):
            return True
    return False


def is_append_only_ledger(rel_path, mapping=None):
    mapping = mapping or load_retention_mapping()
    forms = _candidate_forms(rel_path)
    form_keys = [form.casefold() for form in forms]
    for item in mapping.get("append_only_ledgers", []):
        pat_key = _normalize_rel(item.get("path")).casefold()
        if any(form_key == pat_key for form_key in form_keys):
            return True
    return False


def is_temp_style_path(rel_path, mapping=None):
    """Return the temp-style id for *rel_path* or None (see G5-1)."""
    mapping = mapping or load_retention_mapping()
    rel = _normalize_rel(rel_path)
    parts = [part for part in rel.split("/") if part]
    if not parts:
        return None
    base = parts[-1].lower()
    components = [part.lower() for part in parts]
    for style in mapping.get("temp_file_styles", []):
        for pattern in style.get("patterns", []):
            if ":" not in pattern:
                continue
            kind, value = pattern.split(":", 1)
            value = value.lower()
            if kind == "dir_component" and value in components:
                return style.get("id")
            if kind == "suffix" and base.endswith(value):
                return style.get("id")
            if kind == "basename" and base == value:
                return style.get("id")
            if kind == "basename_prefix" and base.startswith(value):
                return style.get("id")
            if kind == "basename_suffix" and base.endswith(value):
                return style.get("id")
    return None


# ── closeout register / receipt validation ──────────────────────────────────


def _validate_rel_list(register, key, issues):
    value = register.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        issues.append("%s must be a list" % key)
        return []
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            issues.append("%s contains an empty or non-string entry" % key)
            continue
        if "\x00" in item or _raw_path_alias(item):
            issues.append("%s contains an unsafe path: %r" % (key, item))
            continue
        rel = _normalize_rel(item)
        if _has_unsafe_parts(rel):
            issues.append("%s contains an unsafe path: %r" % (key, item))
            continue
        result.append(rel)
    return result


def _is_sha40(value):
    text = str(value or "").strip()
    return len(text) == 40 and all(ch in "0123456789abcdefABCDEF" for ch in text)


def validate_register(register, register_path=None):
    """Validate a closeout register (v1 compatible + D8 v2 extensions)."""
    issues = []
    label = register_path or "closeout-register"
    if not isinstance(register, dict):
        return ["%s: register must be a JSON object" % label]
    schema = register.get("schema")
    if schema not in REGISTER_SCHEMAS:
        issues.append("%s: schema must be one of %s" % (label, list(REGISTER_SCHEMAS)))
    version = register.get("version")
    if not isinstance(version, str) or _semver(version) is None:
        issues.append("%s: version must be a bare X.Y.Z string" % label)
    version_start = register.get("version_start")
    if not isinstance(version_start, str) or not version_start.strip():
        issues.append("%s: version_start is required" % label)
    else:
        try:
            parse_utc(version_start)
        except ValueError:
            issues.append("%s: version_start is not a parseable ISO-8601 timestamp" % label)
    round_branches = register.get("round_branches")
    if not isinstance(round_branches, list):
        issues.append("%s: round_branches must be a list" % label)
        round_branches = []
    seen = set()
    for name in round_branches:
        if not isinstance(name, str) or not name.strip():
            issues.append("%s: round_branches contains an empty or non-string entry" % label)
            continue
        if name in seen:
            issues.append("%s: duplicate round branch %s" % (label, name))
        seen.add(name)
        if name in ("master", "main", "origin/master", "origin/main"):
            issues.append("%s: round_branches must not include protected branch %s" % (label, name))
    dispositions = register.get("branch_dispositions")
    if dispositions is not None:
        if not isinstance(dispositions, dict):
            issues.append("%s: branch_dispositions must be an object" % label)
        else:
            for name, value in dispositions.items():
                if not isinstance(name, str) or not isinstance(value, str) or not value.strip():
                    issues.append("%s: branch_dispositions entries must be non-empty strings" % label)
                    break
    _validate_rel_list(register, "temp_path_prefixes", issues)
    _validate_rel_list(register, "temp_files", issues)
    _validate_rel_list(register, "work_product_prefixes", issues)
    _validate_rel_list(register, "work_directories", issues)
    prefixes = register.get("branch_prefixes")
    if prefixes is not None:
        if not isinstance(prefixes, list) or not all(isinstance(p, str) and p.strip() for p in prefixes):
            issues.append("%s: branch_prefixes must be a list of non-empty strings" % label)
        else:
            for name in round_branches:
                if isinstance(name, str) and not any(name.startswith(p) for p in prefixes):
                    issues.append("%s: round branch %s does not match branch_prefixes %s"
                                  % (label, name, prefixes))
    merge_commit = register.get("merge_commit")
    if merge_commit is not None and not _is_sha40(merge_commit):
        issues.append("%s: merge_commit must be a full 40-hex commit id" % label)
    if "closeout_started" in register and not isinstance(register.get("closeout_started"), bool):
        issues.append("%s: closeout_started must be a boolean" % label)
    # A path cannot be both a temp candidate and a declared work product/dir.
    temp_paths = (
        [_normalize_rel(p) for p in (register.get("temp_path_prefixes") or []) if isinstance(p, str)]
        + [_normalize_rel(p) for p in (register.get("temp_files") or []) if isinstance(p, str)]
    )
    protected = (
        [_normalize_rel(p) for p in (register.get("work_product_prefixes") or []) if isinstance(p, str)]
        + [_normalize_rel(p) for p in (register.get("work_directories") or []) if isinstance(p, str)]
    )
    for temp_path in temp_paths:
        for protected_path in protected:
            if (temp_path == protected_path
                    or temp_path.startswith(protected_path.rstrip("/") + "/")
                    or protected_path.startswith(temp_path.rstrip("/") + "/")):
                issues.append("%s: path %s is both temp and work product/directory (%s)"
                              % (label, temp_path, protected_path))
    return issues


def load_register(path):
    try:
        register = _read_json(path)
    except (OSError, ValueError) as exc:
        raise ValueError("closeout register unreadable (%s): %s" % (path, exc))
    issues = validate_register(register, path)
    if issues:
        raise ValueError("closeout register invalid: " + "; ".join(issues))
    return register


def discover_register(project_root, explicit_path=None, version=None):
    """Find the active closeout register; explicit path wins."""
    project_root = os.path.abspath(str(project_root))
    governance_dir = resolve_governance_dir(project_root)
    issues = []
    candidates = []
    if explicit_path:
        path = os.path.abspath(str(explicit_path))
        if not os.path.isfile(path):
            return {"path": None, "register": None,
                    "issues": ["closeout register not found: %s" % explicit_path],
                    "candidates": []}
        candidates = [path]
    else:
        top = os.path.join(governance_dir, DEFAULT_REGISTER_NAME)
        if os.path.isfile(top):
            candidates.append(top)
        materials = os.path.join(governance_dir, "materials")
        if os.path.isdir(materials):
            try:
                names = sorted(os.listdir(materials))
            except OSError:
                names = []
            for name in names:
                candidate = os.path.join(materials, name, DEFAULT_REGISTER_NAME)
                if os.path.isfile(candidate):
                    candidates.append(candidate)
    loaded = []
    for path in candidates:
        try:
            register = _read_json(path)
        except (OSError, ValueError) as exc:
            issues.append("closeout register unreadable (%s): %s" % (path, exc))
            continue
        path_issues = validate_register(register, path)
        if path_issues:
            issues.extend(path_issues)
            continue
        if version and register.get("version") != version:
            issues.append("register %s version %s != requested %s"
                          % (path, register.get("version"), version))
            continue
        loaded.append((path, register))
    if not loaded:
        if not issues:
            issues.append("no closeout register found (looked at .governance/closeout-register.json "
                          "and .governance/materials/*/closeout-register.json)")
        return {"path": None, "register": None, "issues": issues, "candidates": candidates}
    loaded.sort(key=lambda item: (_semver(item[1].get("version")) or (0, 0, 0)), reverse=True)
    top_version = loaded[0][1].get("version")
    same = [item for item in loaded if item[1].get("version") == top_version]
    if len(same) > 1:
        issues.append("multiple closeout registers for version %s: %s"
                      % (top_version, [item[0] for item in same]))
    return {"path": same[0][0], "register": same[0][1],
            "issues": issues, "candidates": [item[0] for item in loaded]}


# ── discovery scan / registered temp matches ────────────────────────────────


def _creation_timestamp(stat):
    # POSIX caveat: without st_birthtime this falls back to st_ctime (inode
    # metadata-change time); discovery_scan discloses time_source.
    if hasattr(stat, "st_birthtime"):
        return stat.st_birthtime, "st_birthtime"
    return stat.st_ctime, "st_ctime"


def _matches_prefix(rel, prefixes, key_fn=None):
    key_fn = key_fn or _normalize_rel
    rel_key = key_fn(rel)
    for prefix in prefixes:
        prefix = _normalize_rel(prefix).rstrip("/")
        if not prefix:
            continue
        prefix_key = key_fn(prefix)
        if rel_key == prefix_key or rel_key.startswith(prefix_key + "/"):
            return True
    return False


def discovery_scan(project_root, since_iso, register=None, mapping=None,
                   context=None):
    project_root = os.path.abspath(str(project_root))
    register = register or {}
    mapping = mapping or (context or {}).get("mapping") or load_retention_mapping()
    context = context or build_hard_exclusion_context(project_root, mapping)
    since_ts = parse_utc(since_iso)
    registered_prefixes = [
        _normalize_rel(p) for p in (register.get("temp_path_prefixes") or [])
    ] + [_normalize_rel(p) for p in (register.get("temp_files") or [])]
    work_prefixes = [
        _normalize_rel(p) for p in (register.get("work_product_prefixes") or [])
    ]
    work_dirs = [
        _normalize_rel(p) for p in (register.get("work_directories") or [])
    ]
    entries = []
    skipped_dirs = []
    time_source = None
    for dirpath, dirnames, filenames in os.walk(project_root):
        rel_dir = os.path.relpath(dirpath, project_root).replace("\\", "/")
        rel_dir_posix = "" if rel_dir == "." else rel_dir
        keep_dirs = []
        for name in dirnames:
            child = (rel_dir_posix + "/" + name) if rel_dir_posix else name
            full = os.path.join(dirpath, name)
            if name == ".git":
                skipped_dirs.append(child)
                continue
            if _is_link_like_path(full):
                skipped_dirs.append(child)
                continue
            if is_hard_excluded(child, context=context):
                skipped_dirs.append(child)
                continue
            keep_dirs.append(name)
        dirnames[:] = sorted(keep_dirs)
        for name in filenames:
            rel = (rel_dir_posix + "/" + name) if rel_dir_posix else name
            full = os.path.join(dirpath, name)
            if _is_link_like_path(full):
                continue
            if is_hard_excluded(rel, context=context):
                continue
            try:
                file_stat = os.stat(full)
            except OSError:
                continue
            created, source = _creation_timestamp(file_stat)
            time_source = time_source or source
            if created < since_ts:
                continue
            registered = _matches_prefix(
                rel, registered_prefixes,
                key_fn=lambda value: os.path.normcase(_normalize_rel(value)))
            work_product = (
                _matches_prefix(rel, work_prefixes,
                                key_fn=lambda value: _normalize_rel(value).casefold())
                or _matches_prefix(rel, work_dirs,
                                   key_fn=lambda value: _normalize_rel(value).casefold()))
            style = is_temp_style_path(rel, mapping)
            if registered:
                hint = "registered_temp"
            elif work_product:
                hint = "work_product"
            elif rel.casefold().startswith(".governance/"):
                hint = "governance_runtime_file"
            elif style:
                hint = "temp_style_unregistered"
            else:
                hint = "unregistered_unknown"
            entries.append({
                "path": rel,
                "bytes": file_stat.st_size,
                "created_utc": utc_from_timestamp(created),
                "mtime_utc": utc_from_timestamp(file_stat.st_mtime),
                "sha256": _sha256_file(full),
                "registered_temp": registered,
                "work_product": work_product,
                "temp_style": style,
                "source_hint": hint,
            })
    entries.sort(key=lambda item: item["path"])
    return {
        "since": since_iso,
        "time_source": time_source or "unknown",
        "total": len(entries),
        "registered_temp": sum(1 for item in entries if item["registered_temp"]),
        "work_product": sum(1 for item in entries if item["work_product"]),
        "unregistered": sum(1 for item in entries if not item["registered_temp"]),
        "temp_style": sum(1 for item in entries if item["temp_style"]),
        "hard_excluded_dirs_pruned": skipped_dirs,
        "files": entries,
        "notes": (
            "Discovery scan lists files created after version_start outside the "
            "hard-exclusion list. Nothing here is deleted; registered temp files "
            "are the only cleanup candidates, and source-unknown files are "
            "recorded as retained (delete only on explicit user instruction)."),
    }


def _git_run(project_root, argv, git_runner=None, timeout=30):
    if git_runner is not None:
        return git_runner(argv)
    try:
        proc = subprocess.run(
            ["git"] + list(argv),
            cwd=project_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"exit_code": 127, "stdout": "", "stderr": str(exc)}
    return {
        "exit_code": proc.returncode,
        "stdout": proc.stdout.decode("utf-8", "replace"),
        "stderr": proc.stderr.decode("utf-8", "replace"),
    }


def _git_tracked(project_root, rel, git_runner=None):
    outcome = _git_run(project_root, ["ls-files", "--error-unmatch", "--", rel],
                       git_runner=git_runner)
    if outcome["exit_code"] == 0:
        return True
    if outcome["exit_code"] == 1:
        return False
    return None


def registered_temp_matches(project_root, register, context=None,
                            git_runner=None):
    """Existing paths registered as this round's temp files/prefixes."""
    project_root = os.path.abspath(str(project_root))
    context = context or build_hard_exclusion_context(project_root)
    work_prefixes = [
        _normalize_rel(p) for p in (register.get("work_product_prefixes") or [])
    ] + [
        _normalize_rel(p) for p in (register.get("work_directories") or [])
    ]
    entries = {}
    empty_dirs = {}
    tracked_cache = {}

    def add_rejected(rel, via, error):
        rel = _normalize_rel(rel)
        if rel in entries:
            entries[rel]["via"].append(via)
            return
        hard = is_hard_excluded(rel, context=context)
        if hard:
            reason = "hard_excluded"
        elif "symlink" in error or "reparse" in error:
            reason = "symlink_not_deleted"
        else:
            reason = "path_rejected"
        entries[rel] = {
            "path": rel,
            "kind": None,
            "bytes": None,
            "via": [via],
            "hard_excluded": hard,
            "work_product": False,
            "tracked_by_git": None,
            "symlink": reason == "symlink_not_deleted",
            "cleanup_eligible": False,
            "reason": reason,
            "error": error,
        }

    def add_entry(rel, full, via):
        rel = _normalize_rel(rel)
        if rel in entries:
            entries[rel]["via"].append(via)
            return
        try:
            file_stat = os.stat(full)
            size = file_stat.st_size if os.path.isfile(full) else None
        except OSError:
            return
        hard = is_hard_excluded(rel, context=context)
        work_product = _matches_prefix(
            rel, work_prefixes,
            key_fn=lambda value: _normalize_rel(value).casefold())
        is_link = _is_link_like_path(full)
        if rel not in tracked_cache:
            tracked_cache[rel] = _git_tracked(project_root, rel, git_runner=git_runner)
        tracked = tracked_cache[rel]
        reason = None
        if hard:
            reason = "hard_excluded"
        elif work_product:
            reason = "work_product_or_directory"
        elif is_link:
            reason = "symlink_not_deleted"
        elif tracked is True:
            reason = "tracked_by_git"
        elif tracked is None:
            # P3-7: unknown git tracking status is fail-closed (retain).
            reason = "git_tracked_unknown"
        entries[rel] = {
            "path": rel,
            "kind": "dir" if os.path.isdir(full) else "file",
            "bytes": size,
            "via": [via],
            "hard_excluded": hard,
            "work_product": work_product,
            "tracked_by_git": tracked,
            "symlink": is_link,
            "cleanup_eligible": reason is None,
            "reason": reason,
        }

    def walk_registered_dir(root_full, root_rel, via):
        visited_dirs = []
        for dirpath, dirnames, filenames in os.walk(root_full, followlinks=False):
            rel_dir = _rel_from_root(project_root, dirpath)
            visited_dirs.append((rel_dir, dirpath))
            keep_dirs = []
            for name in sorted(dirnames):
                child_dir = os.path.join(dirpath, name)
                if _is_link_like_path(child_dir):
                    add_rejected(
                        _rel_from_root(project_root, child_dir), via,
                        "symlink or reparse point rejected: %s"
                        % _rel_from_root(project_root, child_dir))
                    continue
                keep_dirs.append(name)
            dirnames[:] = keep_dirs
            for name in sorted(filenames):
                child = os.path.join(dirpath, name)
                child_rel = _rel_from_root(project_root, child)
                if _is_link_like_path(child):
                    add_rejected(
                        child_rel, via,
                        "symlink or reparse point rejected: %s" % child_rel)
                    continue
                add_entry(child_rel, child, via)
        for rel_dir, full_dir in visited_dirs:
            if not rel_dir or rel_dir in empty_dirs:
                continue
            try:
                if os.listdir(full_dir):
                    continue
            except OSError:
                continue
            hard = is_hard_excluded(rel_dir, context=context)
            work_product = _matches_prefix(
                rel_dir, work_prefixes,
                key_fn=lambda value: _normalize_rel(value).casefold())
            empty_dirs[rel_dir] = {
                "path": rel_dir,
                "kind": "dir",
                "bytes": None,
                "via": [via],
                "hard_excluded": hard,
                "work_product": work_product,
                "tracked_by_git": None,
                "symlink": False,
                "cleanup_eligible": False,
                "reason": "empty_dir_residual",
            }

    for item in register.get("temp_files") or []:
        rel = _normalize_rel(item)
        full, error = safe_join(project_root, rel)
        if error:
            add_rejected(rel, "temp_files:" + rel, error)
            continue
        if not os.path.exists(full):
            continue
        if os.path.isdir(full):
            walk_registered_dir(full, rel, "temp_files:" + rel)
        else:
            add_entry(rel, full, "temp_files:" + rel)

    for item in register.get("temp_path_prefixes") or []:
        rel = _normalize_rel(item).rstrip("/")
        full, error = safe_join(project_root, rel)
        if error:
            add_rejected(rel, "temp_path_prefixes:" + rel, error)
            continue
        if not os.path.exists(full):
            continue
        if os.path.isdir(full):
            walk_registered_dir(full, rel, "temp_path_prefixes:" + rel)
        else:
            add_entry(rel, full, "temp_path_prefixes:" + rel)

    ordered = [entries[key] for key in sorted(entries)]
    ordered_empty = [empty_dirs[key] for key in sorted(empty_dirs)]
    return {
        "entries": ordered,
        "empty_dirs": ordered_empty,
        "cleanable": [item for item in ordered if item["cleanup_eligible"]],
        "hard_excluded": [item for item in ordered if item["hard_excluded"]],
        "retained_not_cleanable": [
            item for item in ordered
            if not item["cleanup_eligible"] and not item["hard_excluded"]
        ],
        "residual_count": len(ordered) + len(ordered_empty),
        "note": (
            "Only registered current-round temp paths are considered; hard "
            "exclusions, git-tracked/unknown-tracking paths, work products, "
            "symlinks and reparse points are never deleted; empty registered "
            "temp directories count as residual."),
    }


def scan_hard_excluded_temp_files(project_root, since_iso, register,
                                  context=None, mapping=None):
    """List current-round temp-style files inside hard-excluded areas.

    These files are NEVER deleted by the cleanup tool (design §7.6); the
    coordinator cleans them manually.  Registered hard-excluded temp paths are
    listed even when their creation time predates ``version_start``; discovered
    temp-style files are filtered by the version window.
    """
    project_root = os.path.abspath(str(project_root))
    mapping = mapping or (context or {}).get("mapping") or load_retention_mapping()
    context = context or build_hard_exclusion_context(project_root, mapping)
    entries = {}
    since_ts = None
    if since_iso:
        try:
            since_ts = parse_utc(since_iso)
        except ValueError:
            since_ts = None
    temp = registered_temp_matches(project_root, register, context=context)
    for item in temp["hard_excluded"]:
        entries[item["path"]] = {
            "path": item["path"],
            "bytes": item.get("bytes"),
            "created_utc": None,
            "temp_style": is_temp_style_path(item["path"], mapping),
            "source": "registered_temp",
            "via": item.get("via") or [],
        }
    roots = []
    for exclusion in mapping.get("hard_exclusions", []):
        if not isinstance(exclusion, dict):
            continue
        kind = exclusion.get("kind")
        if kind not in ("dir_prefix", "mixed"):
            continue
        for pattern in exclusion.get("patterns") or []:
            pat = _normalize_rel(pattern).rstrip("/")
            if not pat:
                continue
            if kind == "mixed" and "." in os.path.basename(pat):
                continue  # a file pattern, not a directory root
            roots.append((exclusion.get("id"), pat))
    for exclusion_id, pat in roots:
        full, error = safe_join(project_root, pat)
        if error or not os.path.isdir(full) or _is_link_like_path(full):
            continue
        for dirpath, dirnames, filenames in os.walk(full, followlinks=False):
            keep_dirs = []
            for d in sorted(dirnames):
                child_dir = os.path.join(dirpath, d)
                if _is_link_like_path(child_dir):
                    continue
                keep_dirs.append(d)
            dirnames[:] = keep_dirs
            for name in sorted(filenames):
                child = os.path.join(dirpath, name)
                if _is_link_like_path(child):
                    continue
                rel = _rel_from_root(project_root, child)
                style = is_temp_style_path(rel, mapping)
                if not style:
                    continue
                try:
                    file_stat = os.stat(child)
                except OSError:
                    continue
                if since_ts is not None:
                    created, _source = _creation_timestamp(file_stat)
                    if created < since_ts:
                        continue
                else:
                    created = None
                if rel in entries:
                    if "discovered_temp_style" not in entries[rel].get("source", ""):
                        entries[rel]["source"] += "+discovered_temp_style"
                    continue
                entries[rel] = {
                    "path": rel,
                    "bytes": file_stat.st_size,
                    "created_utc": utc_from_timestamp(created),
                    "temp_style": style,
                    "source": "discovered_temp_style",
                    "hard_exclusion": exclusion_id,
                }
    ordered = [entries[key] for key in sorted(entries)]
    return {
        "files": ordered,
        "count": len(ordered),
        "since": since_iso,
        "note": (
            "Hard-excluded current-round temp files are listed only, never "
            "deleted; the coordinator must clean them manually."),
    }


def compute_removable_dirs(project_root, cleanable_rels, register):
    """Directories that become empty after removing *cleanable_rels*."""
    project_root = os.path.abspath(str(project_root))
    scheduled = set(_normalize_rel(rel) for rel in cleanable_rels)
    removable = set()
    prefixes = list(register.get("temp_path_prefixes") or [])
    for item in register.get("temp_files") or []:
        full, error = safe_join(project_root, item)
        if not error and os.path.isdir(full):
            prefixes.append(item)
    for prefix in prefixes:
        prefix = _normalize_rel(prefix).rstrip("/")
        full, error = safe_join(project_root, prefix)
        if error or not os.path.isdir(full) or _is_link_like_path(full):
            continue
        for dirpath, _dirnames, _filenames in os.walk(full, topdown=False,
                                                       followlinks=False):
            rel_dir = _rel_from_root(project_root, dirpath).rstrip("/")
            if not rel_dir or rel_dir == ".":
                continue
            try:
                names = os.listdir(dirpath)
            except OSError:
                continue
            keep = False
            for name in names:
                child = os.path.join(dirpath, name)
                child_rel = _rel_from_root(project_root, child).rstrip("/")
                if _is_link_like_path(child):
                    keep = True
                    break
                if os.path.isdir(child):
                    if child_rel not in removable:
                        keep = True
                        break
                elif child_rel not in scheduled:
                    keep = True
                    break
            if not keep:
                removable.add(rel_dir)
    return sorted(removable, reverse=True)


# ── branch inventory / confirmed merged ─────────────────────────────────────


def _list_branch_refs(project_root, git_runner=None):
    outcome = _git_run(
        project_root,
        ["for-each-ref",
         "--format=%(refname)|%(objectname)|%(creatordate:iso8601)",
         "refs/heads", "refs/remotes"],
        git_runner=git_runner,
    )
    local = {}
    remote = {}
    if outcome["exit_code"] != 0:
        return {"available": False, "error": outcome.get("stderr", "").strip()[:300],
                "local": local, "remote": remote}
    for line in outcome["stdout"].splitlines():
        parts = line.split("|")
        if len(parts) < 3:
            continue
        ref, sha, creatordate = parts[0], parts[1], parts[2]
        if ref.startswith("refs/heads/"):
            local[ref[len("refs/heads/"):]] = {"ref": ref, "sha": sha,
                                               "creatordate_iso": creatordate}
        elif ref.startswith("refs/remotes/"):
            name = ref[len("refs/remotes/"):]
            if name.endswith("/HEAD"):
                continue
            remote[name] = {"ref": ref, "sha": sha,
                            "creatordate_iso": creatordate}
    return {"available": True, "error": None, "local": local, "remote": remote}


def _current_branch(project_root, git_runner=None):
    outcome = _git_run(project_root, ["rev-parse", "--abbrev-ref", "HEAD"],
                       git_runner=git_runner)
    if outcome["exit_code"] != 0:
        return None
    name = outcome["stdout"].strip()
    return None if not name or name == "HEAD" else name


def _merge_base_status(project_root, sha, git_runner=None):
    for target in ("origin/master", "refs/remotes/origin/master"):
        outcome = _git_run(project_root, ["merge-base", "--is-ancestor", sha, target],
                           git_runner=git_runner)
        if outcome["exit_code"] == 0:
            return True, "ancestor_of_%s" % target
        if outcome["exit_code"] == 1:
            return False, "not_ancestor_of_%s" % target
    return None, "merge_base_unavailable"


def _gh_run(project_root, argv, gh_runner=None, timeout=15):
    if gh_runner is not None:
        try:
            return gh_runner(list(argv))
        except Exception as exc:  # noqa: BLE001 - injected runner boundary
            return {"exit_code": 127, "stdout": "", "stderr": str(exc)}
    if shutil.which("gh") is None:
        return {"exit_code": 127, "stdout": "", "stderr": "gh_unavailable"}
    try:
        proc = subprocess.run(
            ["gh"] + list(argv), cwd=project_root,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"exit_code": 127, "stdout": "", "stderr": str(exc)}
    return {
        "exit_code": proc.returncode,
        "stdout": proc.stdout.decode("utf-8", "replace"),
        "stderr": proc.stderr.decode("utf-8", "replace"),
    }


def _pr_merge_status(project_root, branch_name, gh_runner=None):
    outcome = _gh_run(
        project_root,
        ["pr", "view", "--json", "state,mergeCommit", branch_name],
        gh_runner=gh_runner)
    if outcome.get("exit_code") == 127:
        return None, "gh_unavailable"
    if outcome.get("exit_code") != 0:
        return None, "gh_exit_%s" % outcome.get("exit_code")
    try:
        data = json.loads(outcome.get("stdout") or "")
    except ValueError:
        return None, "gh_invalid_json"
    state = str((data or {}).get("state", "")).upper() if isinstance(data, dict) else ""
    if state == "MERGED":
        return True, "pr_merged"
    if state in ("OPEN", "CLOSED"):
        return False, "pr_%s" % state.lower()
    return None, "pr_unknown"


def branch_inventory(project_root, register, git_runner=None, check_pr=False,
                     gh_runner=None):
    project_root = os.path.abspath(str(project_root))
    register = register or {}
    round_names = list(register.get("round_branches") or [])
    dispositions = register.get("branch_dispositions") or {}
    refs = _list_branch_refs(project_root, git_runner=git_runner)
    current = _current_branch(project_root, git_runner=git_runner)
    entries = []
    for name in round_names:
        local = refs["local"].get(name)
        remote_key = "origin/" + name
        remote = refs["remote"].get(remote_key)
        present = bool(local or remote)
        sha = local["sha"] if local else (remote["sha"] if remote else None)
        merged = None
        basis = "not_present"
        if present:
            if not refs["available"]:
                merged, basis = None, "git_unavailable"
            else:
                merged, basis = _merge_base_status(project_root, sha,
                                                   git_runner=git_runner)
                if merged is not True and check_pr:
                    pr_merged, pr_basis = _pr_merge_status(
                        project_root, name, gh_runner=gh_runner)
                    if pr_merged is True:
                        merged, basis = True, pr_basis
                    elif pr_merged is None:
                        # PR state unavailable: disclose unknown instead of
                        # pretending the branch is unmerged (no auto-delete).
                        merged, basis = None, basis + "+" + pr_basis
                    else:
                        basis = basis + "+" + pr_basis
        disposition = dispositions.get(name)
        existing_refs = []
        if local:
            existing_refs.append({"ref": local["ref"], "kind": "local",
                                  "sha": local["sha"]})
        if remote:
            existing_refs.append({"ref": remote["ref"],
                                  "kind": "remote_tracking",
                                  "sha": remote["sha"]})
        unmerged_with_disposition = (merged is False and bool(disposition))
        residual = bool(present and not unmerged_with_disposition)
        if not present:
            action = "none"
        elif merged is True:
            action = "delete_refs"
        elif merged is False and disposition:
            action = "retain_unmerged_registered_disposition"
        elif merged is False:
            action = "retain_unmerged_missing_disposition"
        else:
            action = "retain_unknown_merge_state"
        entries.append({
            "name": name,
            "exists_local": bool(local),
            "exists_remote_origin": bool(remote),
            "existing_refs": existing_refs,
            "sha_local": local["sha"] if local else None,
            "sha_remote": remote["sha"] if remote else None,
            "merged_into_origin_master": merged,
            "merge_basis": basis,
            "disposition": disposition,
            "unmerged_without_disposition": bool(
                present and merged is False and not disposition),
            "unmerged_with_disposition": unmerged_with_disposition,
            "counted_in_residual": residual,
            "action": action,
        })
    round_names_set = set(round_names)
    other = []
    for name in sorted(refs["local"]):
        if name not in round_names_set and name not in ("master", "main"):
            other.append({"scope": "local", "name": name,
                          "sha": refs["local"][name]["sha"]})
    for name in sorted(refs["remote"]):
        short = name.split("/", 1)[1] if "/" in name else name
        if short not in round_names_set and name not in ("origin/master", "origin/main"):
            other.append({"scope": "remote", "name": name,
                          "sha": refs["remote"][name]["sha"]})
    return {
        "git_available": refs["available"],
        "git_error": refs.get("error"),
        "current_branch": current,
        "round_branches": entries,
        "round_branch_register_count": len(round_names),
        "round_branches_present": sum(
            1 for item in entries if item["exists_local"] or item["exists_remote_origin"]),
        "residual_branch_ref_count": sum(
            len(item["existing_refs"]) for item in entries if item["counted_in_residual"]),
        "residual_branch_count": sum(1 for item in entries if item["counted_in_residual"]),
        "unmerged_without_disposition": sum(
            1 for item in entries if item["unmerged_without_disposition"]),
        "other_branches": other,
        "note": (
            "Round membership comes only from the registered closeout list; "
            "unmerged branches with a registered disposition are retained and "
            "not counted as residual; only confirmed-merged refs are deletable."),
    }


def _branch_delete_plan(project_root, inventory):
    current = inventory.get("current_branch")
    deletes = []
    retained = []
    for entry in inventory.get("round_branches") or []:
        if not entry["existing_refs"]:
            continue
        if entry["merged_into_origin_master"] is not True:
            reason = ("unmerged_with_registered_disposition"
                      if entry["unmerged_with_disposition"]
                      else ("unmerged_without_disposition"
                            if entry["merged_into_origin_master"] is False
                            else "merge_state_unknown"))
            retained.append({"name": entry["name"], "reason": reason,
                             "disposition": entry.get("disposition"),
                             "existing_refs": entry["existing_refs"],
                             "merged_into_origin_master": entry["merged_into_origin_master"],
                             "merge_basis": entry["merge_basis"]})
            continue
        for ref in entry["existing_refs"]:
            if ref["kind"] == "local" and (entry["name"] == current
                                           or entry["name"] in ("master", "main")):
                retained.append({"name": entry["name"],
                                 "reason": "current_or_protected_branch",
                                 "disposition": entry.get("disposition"),
                                 "existing_refs": [ref],
                                 "merged_into_origin_master": True,
                                 "merge_basis": entry["merge_basis"]})
                continue
            deletes.append({
                "name": entry["name"],
                "ref": ref["ref"],
                "kind": ref["kind"],
                "sha": ref["sha"],
                "merge_basis": entry["merge_basis"],
            })
    return deletes, retained


def apply_branch_deletes(project_root, deletes, git_runner=None):
    deleted = []
    errors = []
    for item in deletes:
        outcome = _git_run(
            project_root,
            ["update-ref", "-d", item["ref"], item["sha"]],
            git_runner=git_runner,
        )
        if outcome["exit_code"] == 0:
            deleted.append(item)
        else:
            errors.append({
                "ref": item["ref"],
                "error": outcome.get("stderr", "").strip()[:300],
            })
    return deleted, errors


# ── plan / apply ────────────────────────────────────────────────────────────


def _work_directory_entries(project_root, register):
    entries = []
    for item in register.get("work_directories") or []:
        rel = _normalize_rel(item).rstrip("/")
        full, error = safe_join(project_root, rel)
        if error:
            entries.append({"path": rel, "exists": False, "action": "invalid_path",
                            "error": error})
            continue
        entries.append({
            "path": rel,
            "exists": os.path.exists(full),
            "action": "listed_only_never_cleaned",
        })
    return entries


def _unknown_retained(discovery):
    retained = []
    for entry in discovery.get("files") or []:
        if entry.get("registered_temp") or entry.get("work_product"):
            continue
        item = dict(entry)
        item["deleted"] = False
        item["reason"] = "source_unknown_or_unregistered_retained"
        retained.append(item)
    return retained


def build_plan(project_root, register_path=None, receipt_path=None, since=None,
               mapping=None, git_runner=None, check_pr=False, version=None,
               gh_runner=None):
    project_root = os.path.abspath(str(project_root))
    mapping = mapping or load_retention_mapping()
    context = build_hard_exclusion_context(project_root, mapping)
    discovery = discover_register(project_root, explicit_path=register_path,
                                  version=version)
    errors = list(discovery.get("issues") or [])
    # P3-6: validate an explicit --receipt path even in dry-run (zero writes).
    if receipt_path:
        _target, receipt_error = _validate_receipt_path(project_root, receipt_path)
        if receipt_error:
            errors.append(receipt_error)
    plan = {
        "schema": PLAN_SCHEMA,
        "mode": "dry_run",
        "status": "error" if errors else "ok",
        "version": version,
        "project_root": project_root,
        "register": {"path": discovery.get("path")},
        "effective_since": None,
        "would_delete_temp_files": [],
        "would_delete_temp_dirs": [],
        "would_delete_branch_refs": [],
        "would_delete_remote_tracking_refs": [],
        "hard_excluded_registered_temp": [],
        "retained_registered_temp": [],
        "empty_registered_temp_dirs": [],
        "retained_branches": [],
        "retained_unknown_files": [],
        "discovery_scan": {},
        "work_directories": [],
        "hard_exclusions_untouched": True,
        "hard_exclusions_touched": [],
        "summary": {},
        "errors": errors,
        "warnings": [],
    }
    if discovery.get("register") is None:
        return plan
    register = discovery["register"]
    register_file = discovery["path"]
    plan["version"] = register.get("version")
    plan["register"] = {
        "path": _rel_from_root(project_root, register_file),
        "sha256": _sha256_file(register_file),
        "schema": register.get("schema"),
        "version": register.get("version"),
        "version_start": register.get("version_start"),
    }
    effective_since = register.get("version_start") or since
    if not effective_since:
        errors.append("version_start is missing and --since was not provided")
        plan["status"] = "error"
        return plan
    try:
        parse_utc(effective_since)
    except ValueError:
        errors.append("invalid version_start/since timestamp: %r" % effective_since)
        plan["status"] = "error"
        return plan
    plan["effective_since"] = effective_since
    temp = registered_temp_matches(project_root, register, context=context,
                                   git_runner=git_runner)
    cleanable_rels = [item["path"] for item in temp["cleanable"]]
    removable_dirs = [
        rel for rel in compute_removable_dirs(
            project_root, cleanable_rels, register)
        if not is_hard_excluded(rel, context=context)
    ]
    inventory = branch_inventory(project_root, register, git_runner=git_runner,
                                 check_pr=check_pr, gh_runner=gh_runner)
    deletes, retained_branches = _branch_delete_plan(project_root, inventory)
    local_deletes = [item for item in deletes if item["kind"] == "local"]
    remote_deletes = [item for item in deletes if item["kind"] == "remote_tracking"]
    scan = discovery_scan(project_root, effective_since, register=register,
                          mapping=mapping, context=context)
    unknown = _unknown_retained(scan)
    work_dirs = _work_directory_entries(project_root, register)
    plan.update({
        "would_delete_temp_files": temp["cleanable"],
        "would_delete_temp_dirs": removable_dirs,
        "would_delete_branch_refs": local_deletes,
        "would_delete_remote_tracking_refs": remote_deletes,
        "hard_excluded_registered_temp": temp["hard_excluded"],
        "retained_registered_temp": temp["retained_not_cleanable"],
        "empty_registered_temp_dirs": temp.get("empty_dirs") or [],
        "retained_branches": retained_branches,
        "retained_unknown_files": unknown,
        "discovery_scan": scan,
        "work_directories": work_dirs,
        "branch_inventory": inventory,
        "branch_dispositions": dict(register.get("branch_dispositions") or {}),
        "summary": {
            "would_delete_files": len(temp["cleanable"]),
            "would_delete_bytes": sum(int(item.get("bytes") or 0)
                                      for item in temp["cleanable"]),
            "would_delete_dirs": len(removable_dirs),
            "would_delete_branch_refs": len(local_deletes),
            "would_delete_remote_tracking_refs": len(remote_deletes),
            "hard_excluded_registered_temp": len(temp["hard_excluded"]),
            "retained_registered_temp": len(temp["retained_not_cleanable"]),
            "empty_registered_temp_dirs": len(temp.get("empty_dirs") or []),
            "retained_branches": len(retained_branches),
            "retained_unknown_files": len(unknown),
            "discovery_total": scan.get("total", 0),
            "work_directories_listed": len(work_dirs),
        },
    })
    if errors:
        plan["status"] = "error"
        plan["errors"] = errors
    return plan


def _validate_receipt_path(project_root, receipt_path):
    project_root = os.path.abspath(str(project_root))
    governance_dir = resolve_governance_dir(project_root)
    raw = str(receipt_path or "")
    if not raw.strip() or "\x00" in raw or _raw_path_alias(raw):
        return None, "receipt path rejected: %s" % raw
    try:
        target = os.path.abspath(raw)
    except (OSError, ValueError) as exc:
        return None, "receipt path rejected: %s (%s)" % (raw, exc)
    try:
        rel = os.path.relpath(target, project_root).replace("\\", "/")
    except ValueError:
        return None, "receipt path must stay inside .governance/: %s" % receipt_path
    if rel == ".." or rel.startswith("../") or rel.startswith("/"):
        return None, "receipt path must stay inside .governance/: %s" % receipt_path
    full, error = safe_join(project_root, rel)
    if error:
        return None, "receipt path rejected: %s" % error
    try:
        gov_real = os.path.normcase(os.path.realpath(governance_dir))
        target_real = os.path.normcase(os.path.realpath(full))
        if os.path.commonpath([gov_real, target_real]) != gov_real:
            return None, "receipt path must stay inside .governance/: %s" % receipt_path
    except ValueError:
        return None, "receipt path must stay inside .governance/: %s" % receipt_path
    return full, None


def apply_plan(project_root, plan, receipt_path=None, git_runner=None):
    project_root = os.path.abspath(str(project_root))
    if plan.get("status") != "ok" or plan.get("errors"):
        return {"status": "refused", "errors": list(plan.get("errors") or []),
                "receipt": None, "exit_code": 2}
    register_info = plan.get("register") or {}
    # Resolve and validate the receipt target BEFORE deleting anything: an
    # invalid receipt path must refuse with zero side effects.
    if receipt_path:
        target, error = _validate_receipt_path(project_root, receipt_path)
    else:
        register_file = register_info.get("path")
        if register_file and not os.path.isabs(register_file):
            register_abs = os.path.join(project_root, *register_file.split("/"))
            target = os.path.join(os.path.dirname(register_abs),
                                  DEFAULT_CLEANUP_RECEIPT_NAME)
        else:
            target = os.path.join(resolve_governance_dir(project_root),
                                  DEFAULT_CLEANUP_RECEIPT_NAME)
        target, error = _validate_receipt_path(project_root, target)
    if error:
        return {"status": "refused", "errors": [error], "receipt": None,
                "exit_code": 2}
    # P3-5: never overwrite an existing cleanup receipt (would lose prior
    # deletion history).
    if os.path.lexists(target):
        return {"status": "refused",
                "errors": ["cleanup receipt already exists; refusing to "
                           "overwrite: %s" % _rel_from_root(project_root, target)],
                "receipt": None, "exit_code": 2}
    try:
        mapping = load_retention_mapping()
        context = build_hard_exclusion_context(project_root, mapping)
    except ValueError as exc:
        return {"status": "refused", "errors": ["retention mapping invalid: %s" % exc],
                "receipt": None, "exit_code": 2}
    # P1-2 / P3-11: revalidate every planned deletion against path safety,
    # symlink/reparse containment and hard exclusions BEFORE touching files.
    validated_files = []
    validated_dirs = []
    plan_errors = []
    for item in plan.get("would_delete_temp_files") or []:
        raw_rel = item.get("path") if isinstance(item, dict) else item
        rel = _normalize_rel(raw_rel)
        if not rel or _has_unsafe_parts(rel):
            plan_errors.append({"path": raw_rel, "error": "unsafe relative path"})
            continue
        full, join_error = safe_join(project_root, rel)
        if join_error:
            plan_errors.append({"path": rel, "error": join_error})
            continue
        if is_hard_excluded(rel, context=context):
            plan_errors.append({"path": rel,
                                "error": "hard-excluded path refused at apply time"})
            continue
        if not os.path.isfile(full):
            continue
        if _is_link_like_path(full):
            plan_errors.append({"path": rel,
                                "error": "symlink or reparse point refused"})
            continue
        tracked = _git_tracked(project_root, rel, git_runner=git_runner)
        if tracked is not False:
            plan_errors.append({
                "path": rel,
                "error": "git tracking state %s; refused" % (
                    "tracked" if tracked is True else "unknown")})
            continue
        validated_files.append((rel, full))
    for item in plan.get("would_delete_temp_dirs") or []:
        raw_rel = item.get("path") if isinstance(item, dict) else item
        rel = _normalize_rel(raw_rel).rstrip("/")
        if not rel or _has_unsafe_parts(rel):
            plan_errors.append({"path": raw_rel, "error": "unsafe relative path"})
            continue
        full, join_error = safe_join(project_root, rel)
        if join_error:
            plan_errors.append({"path": rel, "error": join_error})
            continue
        if is_hard_excluded(rel, context=context):
            plan_errors.append({"path": rel,
                                "error": "hard-excluded directory refused at apply time"})
            continue
        if not os.path.isdir(full):
            continue
        if _is_link_like_path(full):
            plan_errors.append({"path": rel,
                                "error": "symlink or reparse point refused"})
            continue
        validated_dirs.append((rel, full))
    if plan_errors:
        return {"status": "refused", "errors": plan_errors, "receipt": None,
                "exit_code": 2}
    deleted_files = []
    errors = []
    for rel, full in validated_files:
        try:
            size = os.path.getsize(full)
            os.remove(full)
            deleted_files.append({"path": rel, "bytes": size})
        except OSError as exc:
            errors.append({"path": rel, "error": "%s: %s" % (type(exc).__name__, exc)})
    deleted_dirs = []
    for rel, full in validated_dirs:
        try:
            os.rmdir(full)
            deleted_dirs.append(rel)
        except OSError as exc:
            errors.append({"path": rel, "error": "%s: %s" % (type(exc).__name__, exc)})
    branch_deletes = list(plan.get("would_delete_branch_refs") or []) + list(
        plan.get("would_delete_remote_tracking_refs") or [])
    deleted_branch_refs, branch_errors = apply_branch_deletes(
        project_root, branch_deletes, git_runner=git_runner)
    errors.extend(branch_errors)
    deleted_local = [item for item in deleted_branch_refs if item["kind"] == "local"]
    deleted_remote = [item for item in deleted_branch_refs
                      if item["kind"] == "remote_tracking"]
    # Derive the untouched declaration from the actual deleted set (P3-11).
    deleted_paths = [item["path"] for item in deleted_files] + list(deleted_dirs)
    touched_hard = [path for path in deleted_paths
                    if is_hard_excluded(path, context=context)]
    hard_untouched = not touched_hard

    receipt = {
        "schema": CLEANUP_RECEIPT_SCHEMA,
        "version": plan.get("version"),
        "applied": True,
        "applied_at": _utc_now(),
        "register": {
            "path": register_info.get("path"),
            "sha256": register_info.get("sha256"),
            "schema": register_info.get("schema"),
            "version": register_info.get("version"),
            "version_start": register_info.get("version_start"),
        },
        "summary": {
            "deleted_files": len(deleted_files),
            "deleted_bytes": sum(item["bytes"] for item in deleted_files),
            "deleted_dirs": len(deleted_dirs),
            "deleted_branch_refs": len(deleted_local),
            "deleted_remote_tracking_refs": len(deleted_remote),
            "retained_branches": len(plan.get("retained_branches") or []),
            "retained_registered_temp": len(
                plan.get("retained_registered_temp") or []),
            "retained_unknown_files": len(plan.get("retained_unknown_files") or []),
            "hard_excluded_registered_temp": len(
                plan.get("hard_excluded_registered_temp") or []),
        },
        "deleted_temp_files": deleted_files,
        "deleted_temp_dirs": deleted_dirs,
        "deleted_branch_refs": deleted_local,
        "deleted_remote_tracking_refs": deleted_remote,
        "hard_excluded_registered_temp": plan.get("hard_excluded_registered_temp") or [],
        "hard_exclusions_untouched": hard_untouched,
        "hard_exclusions_touched": touched_hard,
        "retained_registered_temp": plan.get("retained_registered_temp") or [],
        "retained_branches": plan.get("retained_branches") or [],
        "branch_dispositions": dict(plan.get("branch_dispositions") or {}),
        "retained_unknown_files": plan.get("retained_unknown_files") or [],
        "discovery_scan": plan.get("discovery_scan") or {},
        "work_directories": plan.get("work_directories") or [],
        "errors": errors,
        "notes": [
            "Hard exclusions were not touched; hard-excluded registered temp "
            "paths are listed for manual coordinator cleanup and were never deleted.",
            "Discovery-scan files of unknown source are retained (deleted=false); "
            "deleting them requires explicit user instruction.",
            "Remote branch deletion on origin is not performed offline; "
            "origin_remote_branch_deleted=unknown_offline (local remote-tracking "
            "refs of confirmed-merged branches are removed).",
        ],
        "origin_remote_branch_deleted": "unknown_offline",
    }
    receipt["receipt_path"] = _rel_from_root(project_root, target)
    try:
        _write_json_atomic(target, receipt)
    except OSError as exc:
        errors.append({"path": receipt["receipt_path"],
                       "error": "%s: %s" % (type(exc).__name__, exc)})
        receipt["errors"] = errors
        return {"status": "error", "errors": errors, "receipt": receipt,
                "exit_code": 1}
    return {
        "status": "ok" if not errors else "error",
        "errors": errors,
        "receipt": receipt,
        "receipt_path": receipt["receipt_path"],
        "exit_code": 0 if not errors else 1,
    }


# ── text rendering / CLI ────────────────────────────────────────────────────


def _display_limit():
    return 20


def format_plan_text(plan):
    lines = []
    lines.append("Closeout cleanup plan (dry-run; no files written)")
    lines.append("version: %s | register: %s" % (
        plan.get("version"), (plan.get("register") or {}).get("path")))
    lines.append("effective_since: %s" % plan.get("effective_since"))
    if plan.get("errors"):
        lines.append("errors:")
        for error in plan["errors"]:
            lines.append("  - %s" % error)
        return "\n".join(lines) + "\n"
    summary = plan.get("summary") or {}
    lines.append(
        "would delete: %s file(s) (%s B), %s dir(s), %s local branch ref(s), "
        "%s remote-tracking ref(s)" % (
            summary.get("would_delete_files", 0),
            summary.get("would_delete_bytes", 0),
            summary.get("would_delete_dirs", 0),
            summary.get("would_delete_branch_refs", 0),
            summary.get("would_delete_remote_tracking_refs", 0)))
    lines.append(
        "hard-excluded registered temp (never deleted): %s | retained branches: %s | "
        "retained unknown files: %s | discovery total: %s" % (
            summary.get("hard_excluded_registered_temp", 0),
            summary.get("retained_branches", 0),
            summary.get("retained_unknown_files", 0),
            summary.get("discovery_total", 0)))
    lines.append("hard_exclusions_untouched: true")
    limit = _display_limit()
    for title, key in (
            ("would_delete_temp_files", "path"),
            ("would_delete_temp_dirs", None),
            ("would_delete_branch_refs", "ref"),
            ("would_delete_remote_tracking_refs", "ref"),
            ("hard_excluded_registered_temp", "path"),
            ("retained_branches", "name"),
            ("retained_unknown_files", "path")):
        items = plan.get(key) or []
        if not items:
            continue
        lines.append("%s (%d):" % (title, len(items)))
        for item in items[:limit]:
            label = item if isinstance(item, str) else item.get(key or "path", item)
            if isinstance(item, dict) and key == "path" and item.get("reason"):
                label = "%s (%s)" % (label, item.get("reason"))
            lines.append("  - %s" % label)
        if len(items) > limit:
            lines.append("  ... and %d more" % (len(items) - limit))
    return "\n".join(lines) + "\n"


def format_result_text(result):
    receipt = result.get("receipt")
    if not receipt:
        lines = ["Closeout cleanup refused/failed"]
        for error in result.get("errors") or []:
            lines.append("  - %s" % (error if isinstance(error, str)
                                     else json.dumps(error, ensure_ascii=False)))
        return "\n".join(lines) + "\n"
    summary = receipt.get("summary") or {}
    lines = [
        "Closeout cleanup applied (receipt: %s)" % result.get("receipt_path"),
        "deleted: %s file(s) (%s B), %s dir(s), %s local branch ref(s), "
        "%s remote-tracking ref(s)" % (
            summary.get("deleted_files", 0), summary.get("deleted_bytes", 0),
            summary.get("deleted_dirs", 0), summary.get("deleted_branch_refs", 0),
            summary.get("deleted_remote_tracking_refs", 0)),
        "retained branches: %s | retained unknown files: %s | "
        "hard-excluded registered temp: %s" % (
            summary.get("retained_branches", 0),
            summary.get("retained_unknown_files", 0),
            summary.get("hard_excluded_registered_temp", 0)),
        "hard_exclusions_untouched: %s" % receipt.get("hard_exclusions_untouched"),
    ]
    if receipt.get("errors"):
        lines.append("errors: %s" % len(receipt["errors"]))
    return "\n".join(lines) + "\n"


def add_arguments(parser):
    parser.add_argument("--register", default=None, metavar="PATH",
                        help="Closeout register JSON (default: discover "
                             ".governance/closeout-register.json or "
                             ".governance/materials/*/closeout-register.json).")
    parser.add_argument("--apply", action="store_true",
                        help="Execute the cleanup (default is a zero-write dry-run).")
    parser.add_argument("--receipt", default=None, metavar="PATH",
                        help="Cleanup receipt path for --apply (must stay inside "
                             ".governance/; default: sibling closeout-cleanup-receipt.json).")
    parser.add_argument("--version", default=None, metavar="X.Y.Z",
                        help="Require the register version to equal this value.")
    parser.add_argument("--since", default=None, metavar="ISO8601",
                        help="Discovery-scan fallback when the register has no version_start.")
    parser.add_argument("--check-pr", action="store_true", dest="check_pr",
                        help="Optional online PR merge-state check via gh when "
                             "git ancestry is inconclusive (offline default: off).")
    parser.add_argument("--format", choices=("json", "text"), default="json",
                        help="JSON plan/receipt (default) or concise text.")


def cmd_closeout_cleanup(args):
    fmt = getattr(args, "format", "json") or "json"
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    from resolve_entry import resolve_host_root
    host_root = getattr(args, "_validated_host_root", None)
    if host_root is None:
        host_root = resolve_host_root(getattr(args, "project_root", None))
    if host_root is None:
        payload = {"schema": PLAN_SCHEMA, "status": "host_root_unavailable",
                   "message": "无法解析宿主项目根。",
                   "remedy": "用 --project-root <目录> 指定包含 .governance/ 的项目根后重试。"}
        _emit(payload, fmt)
        sys.exit(1)
    try:
        plan = build_plan(
            host_root,
            register_path=getattr(args, "register", None),
            receipt_path=getattr(args, "receipt", None),
            since=getattr(args, "since", None),
            check_pr=bool(getattr(args, "check_pr", False)),
            version=getattr(args, "version", None),
        )
    except ValueError as exc:
        payload = {"schema": PLAN_SCHEMA, "status": "error",
                   "errors": [str(exc)]}
        _emit(payload, fmt)
        sys.exit(2)
    if not getattr(args, "apply", False):
        _emit(plan, fmt)
        sys.exit(0 if plan.get("status") == "ok" else 2)
    result = apply_plan(
        host_root, plan,
        receipt_path=getattr(args, "receipt", None),
    )
    if result.get("receipt") and fmt == "json":
        _emit(result["receipt"], fmt)
    elif result.get("receipt"):
        _emit_text(format_result_text(result))
    else:
        _emit({"schema": PLAN_SCHEMA, "status": result.get("status", "refused"),
               "errors": result.get("errors") or []}, fmt)
    sys.exit(int(result.get("exit_code", 2)))


def _emit(payload, fmt):
    if fmt == "text":
        if payload.get("schema") == CLEANUP_RECEIPT_SCHEMA:
            _emit_text(format_result_text({"receipt": payload,
                                           "receipt_path": payload.get("receipt_path")}))
        else:
            _emit_text(format_plan_text(payload))
        return
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _emit_text(text):
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode("utf-8", "replace").decode("ascii", "replace"))
