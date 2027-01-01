"""Check 46 — Closeout Consistency (FEAT-154 / 0.105.0 D8).

Design §10.4 / §10.1 D8 / §7.6.  Verifies the closeout package of the active
version (D8 tooling takes over from 0.105.0):

* (a) the commit recorded in the closeout receipt matches step 1's merge
  commit SHA — the check reads the recorded values only and never compares
  local master with origin/master live (that would false-fire between
  versions);
* (b) registered round branch refs are gone; unmerged branches carry a
  registered disposition and are retained (not counted as residual); only
  confirmed-merged refs may be deleted;
* (c) registered temp path residual is zero (hard-excluded registered temp
  paths are included: the coordinator cleans them manually);
* (d) the target comparison record exists and every reading is traceable to a
  material path + whole-file SHA-256;
* hard-excluded current-round temp files (e.g. ``materials/**/__pycache__``)
  are listed only — never deleted — and reported when not yet manually
  cleaned;
* cleanup receipt consistency (hard exclusions untouched, retained unknown
  files not deleted, counts consistent).

Applicability (G5): the check only applies to versions >= 0.105.0 and only
once closeout has started — i.e. a closeout receipt, cleanup receipt, target
comparison record, or a register with ``closeout_started: true`` exists.  A
lone register (development-time discovery list) or no closeout material at
all yields NOT_APPLICABLE (no issue, no daily `check-governance` false FAIL).
Once triggered, any missing/inconsistent artifact is FAIL (fail-closed).

Blocking semantics: Check 46 is class C in ``release_gate_classes`` — it
blocks closeout (daily full ``check-governance --fail-on-issues``), and it
does NOT block release sign-off (an active release scope zeroes class C via
``release_scope.finalise``).

Read-only; stdlib only; shares register/path/temp logic with
``closeout_cleanup``.
"""

from __future__ import annotations

import json
import os
import re

import citation_unit
import closeout_cleanup as cc

POSTURE = "fail"
POSTURE_SEVERITY = "FAIL"
DISPLAY_LIMIT = 8
CHECK_ID = "46"
TITLE = "Closeout Consistency"

_TARGET_NAME_RE = re.compile(r"^closeout-(\d+\.\d+\.\d+)\.(md|json)$")
_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.S)
_COMMENT_RE = re.compile(
    r"<!--\s*closeout-target-comparison[:\s]*(.*?)-->", re.S)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")

DETECTION_BOUNDARY = (
    "检测边界：只对 >= " + cc.CLOSEOUT_EFFECTIVE_VERSION + " 的版本、且收尾已开始"
    "（收尾回执/清理回执/目标对照记录存在，或收尾清单 closeout_started=true）时生效；"
    "只有收尾清单或没有任何收尾材料时为不适用（开发期不误报；可识别路径的损坏寄存器与显式缺失/"
    "损坏寄存器 fail-closed；多个版本时取 >= " + cc.CLOSEOUT_EFFECTIVE_VERSION + " 的已触发收尾版本中最高）。"
    "生效后核对："
    "(a) 收尾回执 step1_merge.merge_commit 与寄存器 merge_commit 一致（40 位），"
    "step3 local_master == origin_master（40 位）且 equal 非 false（只读记录，不实时比较本地/远端主干；"
    "不要求 local/origin 等于 merge commit，合入后主干前进不误报）；"
    "(b) 本版登记临时分支残留为 0、未合入分支已登记去向（已登记去向不计残留）；"
    "(c) 已登记临时路径/空目录残留为 0；(d) 目标对照记录存在且每个读数可回溯到材料路径与整文件 SHA-256"
    "（经安全路径解析拒绝符号链接/reparse 越界）；"
    "硬排除内本轮临时文件只列清单、不删除（未人工清理即报出）；"
    "清理回执声明硬排除未触碰、寄存器 path/sha256 与当前一致、删除目录/文件在登记范围且 summary 与列表交叉一致。"
    "阻断收尾（不得开工下一版），不阻断发布签核（release_gate_classes class C，发布门内计数归零）。")


# ── discovery helpers ───────────────────────────────────────────────────────


def _rel(project_root, path):
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(project_root))
    except ValueError:
        return path
    rel = rel.replace("\\", "/")
    return path if rel.startswith("..") else rel


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle), None
    except (OSError, ValueError) as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def _task_dirs(governance_dir):
    materials = os.path.join(governance_dir, "materials")
    if not os.path.isdir(materials):
        return []
    try:
        names = sorted(os.listdir(materials))
    except OSError:
        return []
    result = []
    for name in names:
        full = os.path.join(materials, name)
        if os.path.isdir(full) and not os.path.islink(full):
            result.append(full)
    return result


def _named_artifacts(governance_dir, name):
    paths = []
    top = os.path.join(governance_dir, name)
    if os.path.isfile(top):
        paths.append(top)
    for task_dir in _task_dirs(governance_dir):
        candidate = os.path.join(task_dir, name)
        if os.path.isfile(candidate):
            paths.append(candidate)
    return paths


def _target_records(governance_dir):
    """Find closeout-<version>.md/.json under top-level and materials (depth 2)."""
    found = []
    seen = set()

    def consider(path):
        if path in seen or not os.path.isfile(path):
            return
        match = _TARGET_NAME_RE.match(os.path.basename(path))
        if not match:
            return
        seen.add(path)
        found.append({"path": path, "version": match.group(1),
                      "ext": match.group(2)})

    top_dir = governance_dir
    try:
        for name in sorted(os.listdir(top_dir)):
            consider(os.path.join(top_dir, name))
    except OSError:
        pass
    for task_dir in _task_dirs(governance_dir):
        try:
            names = sorted(os.listdir(task_dir))
        except OSError:
            continue
        for name in names:
            full = os.path.join(task_dir, name)
            if os.path.isfile(full):
                consider(full)
            elif os.path.isdir(full) and not os.path.islink(full):
                try:
                    sub_names = sorted(os.listdir(full))
                except OSError:
                    continue
                for sub_name in sub_names:
                    consider(os.path.join(full, sub_name))
    return found


def _versioned_entries(paths, kind):
    entries = []
    for path in paths:
        data, error = _load_json(path)
        version = data.get("version") if isinstance(data, dict) else None
        entry = {"path": path, "data": data, "error": error,
                 "version": version, "kind": kind}
        if kind == "register" and data is not None and error is None:
            entry["issues"] = cc.validate_register(data, path)
        else:
            entry["issues"] = []
        entries.append(entry)
    return entries


def _pick_highest(versions):
    best = None
    for version in versions:
        if not cc.version_at_least(version, cc.CLOSEOUT_EFFECTIVE_VERSION):
            continue
        if best is None or cc._semver(version) > cc._semver(best):
            best = version
    return best


def _version_triggered(version, registers, receipts, cleanup_receipts,
                       target_entries):
    """True when closeout has started for *version* (any trigger artifact)."""
    if any(entry.get("version") == version for entry in receipts):
        return True
    if any(entry.get("version") == version for entry in cleanup_receipts):
        return True
    if any(entry.get("version") == version for entry in target_entries):
        return True
    for entry in registers:
        if entry.get("version") != version:
            continue
        if entry.get("error") or entry.get("issues"):
            continue
        data = entry.get("data")
        if isinstance(data, dict) and (
                data.get("closeout_started") is True
                or data.get("closeout_phase") == "closeout"):
            return True
    return False


def _discover(project_root, explicit):
    governance_dir = cc.resolve_governance_dir(project_root)
    register_paths = ([os.path.abspath(explicit["register"])]
                      if explicit.get("register")
                      else _named_artifacts(governance_dir, cc.DEFAULT_REGISTER_NAME))
    receipt_paths = ([os.path.abspath(explicit["receipt"])]
                     if explicit.get("receipt")
                     else _named_artifacts(governance_dir, cc.DEFAULT_RECEIPT_NAME))
    cleanup_paths = ([os.path.abspath(explicit["cleanup_receipt"])]
                     if explicit.get("cleanup_receipt")
                     else _named_artifacts(governance_dir,
                                           cc.DEFAULT_CLEANUP_RECEIPT_NAME))
    target_entries = _target_records(governance_dir)
    if explicit.get("target_record"):
        explicit_path = os.path.abspath(explicit["target_record"])
        match = _TARGET_NAME_RE.match(os.path.basename(explicit_path))
        if match:
            target_entries = [item for item in target_entries
                              if item["path"] != explicit_path]
            target_entries.append({"path": explicit_path,
                                   "version": match.group(1),
                                   "ext": match.group(2)})
        else:
            data, _error = _load_json(explicit_path)
            version = data.get("version") if isinstance(data, dict) else None
            target_entries.append({"path": explicit_path, "version": version,
                                   "ext": os.path.splitext(explicit_path)[1].lstrip(".")})
    # A closeout-<version>.json beside closeout-<version>.md is the optional
    # structured sidecar of the same target comparison record, not a second
    # record.
    md_dirs = set(
        (os.path.dirname(item["path"]), item.get("version"))
        for item in target_entries if item.get("ext") == "md"
    )
    target_entries = [
        item for item in target_entries
        if not (item.get("ext") == "json"
                and (os.path.dirname(item["path"]), item.get("version")) in md_dirs)
    ]
    registers = _versioned_entries(register_paths, "register")
    receipts = _versioned_entries(receipt_paths, "receipt")
    cleanup_receipts = _versioned_entries(cleanup_paths, "cleanup_receipt")
    versions = set()
    for entry in registers + receipts + cleanup_receipts:
        if entry.get("version"):
            versions.add(entry["version"])
    for entry in target_entries:
        if entry.get("version"):
            versions.add(entry["version"])
    effective_versions = {
        version for version in versions
        if cc.version_at_least(version, cc.CLOSEOUT_EFFECTIVE_VERSION)
    }
    triggered_versions = sorted(
        [version for version in effective_versions
         if _version_triggered(version, registers, receipts,
                               cleanup_receipts, target_entries)],
        key=lambda version: cc._semver(version) or (0, 0, 0))
    return {
        "governance_dir": governance_dir,
        "registers": registers,
        "receipts": receipts,
        "cleanup_receipts": cleanup_receipts,
        "target_records": target_entries,
        "version": _pick_highest(triggered_versions),
        "triggered_versions": triggered_versions,
    }


# ── target comparison record ────────────────────────────────────────────────


def _extract_target_doc(md_path, version):
    """Parse the structured closeout-target-comparison/1 block or sidecar."""
    problems = []
    try:
        with open(md_path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeError) as exc:
        return None, ["target comparison record unreadable: %s" % exc], 0
    candidates = []
    for block in _FENCE_RE.findall(text):
        try:
            doc = json.loads(block)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get("schema") == cc.TARGET_COMPARISON_SCHEMA:
            candidates.append(doc)
    for block in _COMMENT_RE.findall(text):
        try:
            doc = json.loads(block)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get("schema") == cc.TARGET_COMPARISON_SCHEMA:
            candidates.append(doc)
    if len(candidates) > 1:
        problems.append("multiple closeout-target-comparison/1 blocks in %s"
                        % _rel_name(md_path))
    if candidates:
        return candidates[0], problems, len(candidates)
    sidecar = os.path.join(os.path.dirname(md_path),
                           "closeout-%s.json" % version)
    if os.path.isfile(sidecar):
        doc, error = _load_json(sidecar)
        if error:
            problems.append("target comparison sidecar unreadable: %s" % error)
            return None, problems, 0
        if isinstance(doc, dict) and doc.get("schema") == cc.TARGET_COMPARISON_SCHEMA:
            return doc, problems, 0
        problems.append("target comparison sidecar has no %s schema"
                        % cc.TARGET_COMPARISON_SCHEMA)
        return None, problems, 0
    problems.append("target comparison record has no machine-readable "
                    "closeout-target-comparison/1 block (and no sidecar "
                    "closeout-%s.json)" % version)
    return None, problems, 0


def _rel_name(path):
    return os.path.basename(path)


def _validate_target_doc(doc, version, project_root, governance_dir):
    findings = []
    stats = {"readings": 0, "evidence": 0, "evidence_verified": 0}
    if not isinstance(doc, dict):
        findings.append({"code": "target_comparison_invalid",
                         "severity": "FAIL",
                         "detail": "target comparison document must be a JSON object"})
        return findings, stats
    if doc.get("schema") != cc.TARGET_COMPARISON_SCHEMA:
        findings.append({"code": "target_comparison_invalid", "severity": "FAIL",
                         "detail": "target comparison schema must be %s"
                                   % cc.TARGET_COMPARISON_SCHEMA})
    if doc.get("version") != version:
        findings.append({"code": "target_comparison_invalid", "severity": "FAIL",
                         "detail": "target comparison version %r != %r"
                                   % (doc.get("version"), version)})
    readings = doc.get("readings")
    if not isinstance(readings, list) or not readings:
        findings.append({"code": "target_comparison_invalid", "severity": "FAIL",
                         "detail": "target comparison has no readings"})
        return findings, stats
    stats["readings"] = len(readings)
    materials_root = os.path.abspath(os.path.join(governance_dir, "materials"))
    for index, reading in enumerate(readings):
        problems = []
        if not isinstance(reading, dict):
            findings.append({"code": "target_comparison_reading_invalid",
                             "severity": "FAIL",
                             "detail": "reading[%d] is not an object" % index})
            continue
        for field in ("target", "metric", "baseline", "reading", "conclusion"):
            value = reading.get(field)
            if not isinstance(value, str) or not value.strip():
                problems.append("missing/empty %s" % field)
        evidence = reading.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            problems.append("evidence must be a non-empty list")
            evidence = []
        for e_index, item in enumerate(evidence):
            stats["evidence"] += 1
            if not isinstance(item, dict):
                problems.append("evidence[%d] is not an object" % e_index)
                continue
            raw_path = item.get("path")
            expected = item.get("sha256")
            if not isinstance(raw_path, str) or not raw_path.strip():
                problems.append("evidence[%d] missing path" % e_index)
                continue
            if not isinstance(expected, str) or not _SHA_RE.match(expected.strip()):
                problems.append("evidence[%d] %s missing/invalid sha256"
                                % (e_index, raw_path))
                continue
            normalized = cc._normalize_rel(raw_path)
            if not (normalized.startswith("materials/")
                    or normalized.startswith(".governance/materials/")):
                problems.append("evidence[%d] %s is not a material path under "
                                ".governance/materials/" % (e_index, raw_path))
                continue
            full, status = citation_unit.safe_governance_path(
                governance_dir, normalized)
            if status == "path_rejected":
                problems.append("evidence[%d] %s rejected (symlink/reparse/"
                                "escape)" % (e_index, raw_path))
                continue
            if status == "path_not_found":
                problems.append("evidence[%d] %s missing" % (e_index, raw_path))
                continue
            try:
                materials_key = os.path.normcase(os.path.realpath(materials_root))
                full_key = os.path.normcase(os.path.realpath(full))
                if os.path.commonpath([materials_key, full_key]) != materials_key:
                    problems.append("evidence[%d] %s escapes .governance/materials/"
                                    % (e_index, raw_path))
                    continue
            except ValueError:
                problems.append("evidence[%d] %s escapes .governance/materials/"
                                % (e_index, raw_path))
                continue
            try:
                actual = cc._sha256_file(full)
            except OSError as exc:
                problems.append("evidence[%d] %s unreadable: %s"
                                % (e_index, raw_path, exc))
                continue
            if actual.lower() != expected.strip().lower():
                problems.append("evidence[%d] %s sha256 mismatch (expected %s, got %s)"
                                % (e_index, raw_path, expected.strip().lower(), actual))
                continue
            stats["evidence_verified"] += 1
        if problems:
            findings.append({
                "code": "target_comparison_reading_invalid",
                "severity": "FAIL",
                "detail": "reading[%d] (%s): %s"
                          % (index, reading.get("target") or "?", "; ".join(problems)),
            })
    return findings, stats


def _in_temp_scope(rel, register):
    """True when *rel* lies under a registered temp prefix/file scope."""
    if register is None:
        return False
    rel = cc._normalize_rel(rel)
    if not rel or cc._has_unsafe_parts(rel):
        return False
    scopes = []
    for key in ("temp_path_prefixes", "temp_files"):
        for item in register.get(key) or []:
            if isinstance(item, str):
                prefix = cc._normalize_rel(item).rstrip("/")
                if prefix:
                    scopes.append(prefix)
    for prefix in scopes:
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    return False


# ── main check ──────────────────────────────────────────────────────────────


def check_closeout_consistency(project_root, *, register_path=None,
                               receipt_path=None, cleanup_receipt_path=None,
                               target_record_path=None, now=None,
                               git_runner=None, check_pr=False,
                               gh_runner=None):
    """Run Check 46 against *project_root* (read-only)."""
    project_root = os.path.abspath(str(project_root))
    explicit = {
        "register": register_path,
        "receipt": receipt_path,
        "cleanup_receipt": cleanup_receipt_path,
        "target_record": target_record_path,
    }
    discovered = _discover(project_root, explicit)
    version = discovered.get("version")
    result = {
        "schema": "closeout-check/1",
        "check": CHECK_ID,
        "title": TITLE,
        "posture": POSTURE,
        "severity": POSTURE_SEVERITY,
        "applicability": "not_applicable",
        "reason": "",
        "version": version,
        "effective_version": cc.CLOSEOUT_EFFECTIVE_VERSION,
        "files": {"register": None, "closeout_receipt": None,
                  "cleanup_receipt": None, "target_comparison": None},
        "findings": [],
        "info": [],
        "issue_count": 0,
        "stats": {},
        "hard_excluded_temp_files": [],
        "branch_inventory": None,
        "target_comparison": {"readings": 0, "evidence": 0, "verified": 0},
        "display_limit": DISPLAY_LIMIT,
        "boundary": DETECTION_BOUNDARY,
        "blocking_semantics": (
            "blocks closeout (daily check-governance FAIL; do not start the "
            "next version); does NOT block release signoff (class C zeroed "
            "under an active release scope)"),
    }
    # P2-4 / P3-10: an explicit register path that is missing or invalid is
    # fail-closed (never silently NOT_APPLICABLE).
    explicit_register = explicit.get("register")
    explicit_register_entry = None
    explicit_register_problem = None
    if explicit_register:
        explicit_abs = os.path.abspath(str(explicit_register))
        for entry in discovered["registers"]:
            if (os.path.normcase(os.path.abspath(entry["path"]))
                    == os.path.normcase(explicit_abs)):
                explicit_register_entry = entry
                break
        if not os.path.isfile(explicit_abs):
            explicit_register_problem = (
                "register_missing",
                "explicit closeout register not found: %s" % explicit_register)
        elif explicit_register_entry is None:
            explicit_register_problem = (
                "register_invalid",
                "explicit closeout register could not be loaded: %s" % explicit_register)
        elif explicit_register_entry.get("error"):
            explicit_register_problem = (
                "register_invalid",
                "%s: %s" % (explicit_register, explicit_register_entry["error"]))
        elif explicit_register_entry.get("issues"):
            explicit_register_problem = (
                "register_invalid",
                "%s: %s" % (explicit_register,
                            "; ".join(explicit_register_entry["issues"])))
    if explicit_register_problem:
        code, detail = explicit_register_problem
        result["applicability"] = "applicable"
        result["reason"] = "explicit closeout register missing/invalid; fail-closed"
        result["findings"] = [{"code": code, "severity": "FAIL", "detail": detail}]
        result["issue_count"] = 1
        result["stats"] = {"version": version, "findings": 1}
        if (explicit_register
                and os.path.isfile(os.path.abspath(str(explicit_register)))):
            result["files"]["register"] = _rel(
                project_root, os.path.abspath(str(explicit_register)))
        return result
    if version is None:
        corrupt_registers = [
            entry for entry in discovered["registers"]
            if (entry.get("error") or entry.get("issues"))
            and (entry.get("version") is None
                 or cc.version_at_least(
                     entry.get("version"), cc.CLOSEOUT_EFFECTIVE_VERSION))
        ]
        if corrupt_registers:
            findings = []
            for entry in corrupt_registers:
                detail = entry.get("error") or "; ".join(entry.get("issues") or [])
                findings.append({
                    "code": "register_invalid", "severity": "FAIL",
                    "detail": "%s: %s" % (_rel(project_root, entry["path"]), detail),
                })
            result["applicability"] = "applicable"
            result["reason"] = "closeout register invalid/unreadable; fail-closed"
            result["findings"] = findings
            result["issue_count"] = len(findings)
            result["stats"] = {"version": None, "findings": len(findings)}
            if len(corrupt_registers) == 1:
                result["files"]["register"] = _rel(
                    project_root, corrupt_registers[0]["path"])
            return result
        result["reason"] = (
            "未发现 >= %s 的已触发收尾版本材料（收尾清单/收尾回执/清理回执/目标对照记录）；"
            "开发期不适用" % cc.CLOSEOUT_EFFECTIVE_VERSION)
        return result

    def same_version(entry):
        return entry.get("version") == version

    registers = [
        entry for entry in discovered["registers"]
        if same_version(entry)
        or (entry.get("version") is None
            and (entry.get("error") or entry.get("issues")))
    ]
    receipts = [entry for entry in discovered["receipts"] if same_version(entry)]
    cleanup_receipts = [entry for entry in discovered["cleanup_receipts"]
                        if same_version(entry)]
    target_entries = [entry for entry in discovered["target_records"]
                      if entry.get("version") == version]
    register_trigger = any(
        isinstance(entry.get("data"), dict)
        and (entry["data"].get("closeout_started") is True
             or entry["data"].get("closeout_phase") == "closeout")
        for entry in registers if not entry.get("error"))
    triggered = bool(receipts or cleanup_receipts or target_entries or register_trigger)
    if not triggered:
        result["reason"] = (
            "发现 %s 的收尾清单但收尾尚未开始（无收尾回执/清理回执/目标对照记录，"
            "closeout_started 未置 true）；开发期不适用" % version)
        result["files"]["register"] = _rel(project_root, registers[0]["path"]) if registers else None
        return result

    result["applicability"] = "applicable"
    result["reason"] = "closeout started for version %s" % version
    findings = []
    info = []
    try:
        mapping = cc.load_retention_mapping()
        context = cc.build_hard_exclusion_context(project_root, mapping)
    except ValueError as exc:
        result["findings"] = [{
            "code": "retention_mapping_invalid",
            "severity": "FAIL",
            "detail": str(exc),
        }]
        result["issue_count"] = 1
        result["stats"] = {"version": version, "findings": 1}
        return result

    # ── register ──
    valid_registers = [entry for entry in registers
                       if not entry.get("error") and not entry.get("issues")]
    invalid_registers = [entry for entry in registers
                         if entry.get("error") or entry.get("issues")]
    for entry in invalid_registers:
        detail = entry.get("error") or "; ".join(entry.get("issues") or [])
        findings.append({"code": "register_invalid", "severity": "FAIL",
                         "detail": "%s: %s" % (_rel(project_root, entry["path"]), detail)})
    if len(valid_registers) > 1:
        findings.append({"code": "register_ambiguous", "severity": "FAIL",
                         "detail": "multiple closeout registers for %s: %s"
                                   % (version, [_rel(project_root, e["path"])
                                                for e in valid_registers])})
    register_entry = valid_registers[0] if valid_registers else None
    register = register_entry["data"] if register_entry else None
    if register_entry is None:
        findings.append({"code": "register_missing", "severity": "FAIL",
                         "detail": "closeout register for %s is missing or unreadable" % version})
    else:
        result["files"]["register"] = _rel(project_root, register_entry["path"])

    # ── closeout receipt (steps 1-3) and (a) ──
    receipt_entry = None
    if len(receipts) > 1:
        findings.append({"code": "closeout_receipt_ambiguous", "severity": "FAIL",
                         "detail": "multiple closeout receipts for %s: %s"
                                   % (version, [_rel(project_root, e["path"])
                                                for e in receipts])})
    if receipts:
        receipt_entry = receipts[0]
        result["files"]["closeout_receipt"] = _rel(project_root, receipt_entry["path"])
    else:
        findings.append({"code": "closeout_receipt_missing", "severity": "FAIL",
                         "detail": "closeout receipt (%s) for %s is missing"
                                   % (cc.DEFAULT_RECEIPT_NAME, version)})
    if receipt_entry is not None:
        data = receipt_entry["data"]
        if receipt_entry.get("error") or not isinstance(data, dict):
            findings.append({"code": "closeout_receipt_invalid", "severity": "FAIL",
                             "detail": "closeout receipt unreadable: %s"
                                       % (receipt_entry.get("error") or "not an object")})
        else:
            if data.get("schema") != cc.RECEIPT_SCHEMA:
                findings.append({"code": "closeout_receipt_invalid", "severity": "FAIL",
                                 "detail": "closeout receipt schema must be %s"
                                           % cc.RECEIPT_SCHEMA})
            if data.get("version") != version:
                findings.append({"code": "closeout_receipt_invalid", "severity": "FAIL",
                                 "detail": "closeout receipt version %r != %r"
                                           % (data.get("version"), version)})
            step1 = data.get("step1_merge") if isinstance(data.get("step1_merge"), dict) else {}
            step3 = data.get("step3_master_sync") if isinstance(
                data.get("step3_master_sync"), dict) else {}
            merge_commit = str(step1.get("merge_commit") or "").strip()
            local_master = str(step3.get("local_master") or "").strip()
            origin_master = str(step3.get("origin_master") or "").strip()
            if not cc._is_sha40(merge_commit):
                findings.append({"code": "step1_merge_commit_missing",
                                 "severity": "FAIL",
                                 "detail": "closeout receipt lacks a full 40-hex "
                                           "step1_merge.merge_commit"})
            if not cc._is_sha40(local_master) or not cc._is_sha40(origin_master):
                findings.append({"code": "master_sync_missing", "severity": "FAIL",
                                 "detail": "closeout receipt lacks full 40-hex "
                                           "step3_master_sync local/origin master ids"})
            elif local_master.lower() != origin_master.lower():
                findings.append({"code": "master_sync_mismatch", "severity": "FAIL",
                                 "detail": "recorded local_master %s != origin_master %s"
                                           % (local_master, origin_master)})
            if step3.get("equal") is False:
                findings.append({"code": "master_sync_mismatch", "severity": "FAIL",
                                 "detail": "closeout receipt records step3 equal=false"})
            register_merge = (register or {}).get("merge_commit")
            if register is not None and not cc._is_sha40(register_merge):
                findings.append({"code": "register_merge_commit_missing",
                                 "severity": "FAIL",
                                 "detail": "closeout register lacks a full 40-hex "
                                           "merge_commit (step 1 merge commit SHA)"})
            if cc._is_sha40(merge_commit):
                if cc._is_sha40(register_merge) and \
                        merge_commit.lower() != register_merge.strip().lower():
                    findings.append({
                        "code": "commit_mismatch", "severity": "FAIL",
                        "detail": "closeout receipt step1_merge.merge_commit %s != "
                                  "register merge_commit %s"
                                  % (merge_commit, register_merge)})

    # ── (b) branches ──
    inventory = None
    if register is not None:
        inventory = cc.branch_inventory(project_root, register,
                                        git_runner=git_runner,
                                        check_pr=check_pr,
                                        gh_runner=gh_runner)
        result["branch_inventory"] = inventory
        if not inventory.get("git_available") and register.get("round_branches"):
            findings.append({"code": "git_unavailable", "severity": "FAIL",
                             "detail": "cannot determine branch merge state: %s"
                                       % (inventory.get("git_error") or "git unavailable")})
        for entry in inventory.get("round_branches") or []:
            refs = entry.get("existing_refs") or []
            if not refs:
                continue
            names = ", ".join(ref["ref"] for ref in refs)
            if entry.get("merged_into_origin_master") is True:
                findings.append({
                    "code": "branch_ref_residual", "severity": "FAIL",
                    "detail": "confirmed-merged round branch %s still has ref(s): %s"
                              % (entry["name"], names)})
            elif entry.get("merged_into_origin_master") is False:
                if entry.get("disposition"):
                    info.append("unmerged branch %s retained with disposition: %s"
                                % (entry["name"], entry["disposition"]))
                else:
                    findings.append({
                        "code": "unmerged_branch_without_disposition",
                        "severity": "FAIL",
                        "detail": "unmerged branch %s exists without a registered "
                                  "disposition: %s" % (entry["name"], names)})
            else:
                findings.append({
                    "code": "branch_merge_state_unknown", "severity": "FAIL",
                    "detail": "merge state of round branch %s is unknown (%s); "
                              "refs retained: %s"
                              % (entry["name"], entry.get("merge_basis"), names)})

    # ── (c) registered temp residual + hard-excluded temp list ──
    temp_residual = 0
    hard_scan = {"files": [], "count": 0}
    if register is not None:
        temp = cc.registered_temp_matches(project_root, register,
                                          context=context, git_runner=git_runner)
        temp_residual = temp["residual_count"]
        if temp_residual:
            paths = [item["path"] + (" [hard-excluded; manual cleanup]"
                                     if item.get("hard_excluded") else "")
                     for item in temp["entries"]]
            paths.extend(item["path"] + " [empty registered temp directory]"
                         for item in temp.get("empty_dirs") or [])
            findings.append({
                "code": "registered_temp_residual", "severity": "FAIL",
                "detail": "%d registered temp path(s) still exist: %s"
                          % (temp_residual, ", ".join(paths[:8])
                             + (" ..." if len(paths) > 8 else ""))})
        hard_scan = cc.scan_hard_excluded_temp_files(
            project_root, register.get("version_start"), register,
            context=context, mapping=mapping)
        if hard_scan["files"]:
            paths = [item["path"] for item in hard_scan["files"]]
            findings.append({
                "code": "hard_excluded_temp_files_remain", "severity": "FAIL",
                "detail": "%d hard-excluded current-round temp file(s) remain "
                          "(list only, never deleted; coordinator must clean "
                          "manually): %s"
                          % (len(paths), ", ".join(paths[:8])
                             + (" ..." if len(paths) > 8 else ""))})
    result["hard_excluded_temp_files"] = hard_scan["files"]

    # ── (d) target comparison record ──
    target_stats = {"readings": 0, "evidence": 0, "evidence_verified": 0}
    if not target_entries:
        findings.append({"code": "target_comparison_missing", "severity": "FAIL",
                         "detail": "target comparison record closeout-%s.md is missing"
                                   % version})
    else:
        if len(target_entries) > 1:
            findings.append({"code": "target_comparison_ambiguous", "severity": "FAIL",
                             "detail": "multiple target comparison records for %s: %s"
                                       % (version, [_rel(project_root, e["path"])
                                                    for e in target_entries])})
        md_entries = [e for e in target_entries if e.get("ext") == "md"]
        json_entries = [e for e in target_entries if e.get("ext") == "json"]
        md_entry = md_entries[0] if md_entries else None
        json_entry = json_entries[0] if json_entries else None
        chosen = md_entry or json_entry
        if chosen is not None:
            result["files"]["target_comparison"] = _rel(project_root, chosen["path"])
        if md_entry is None:
            findings.append({"code": "target_comparison_markdown_missing",
                             "severity": "FAIL",
                             "detail": "target comparison markdown closeout-%s.md is "
                                       "missing (structured json alone is not enough)"
                                       % version})
        if md_entry is not None:
            doc, problems, _count = _extract_target_doc(md_entry["path"], version)
            for problem in problems:
                findings.append({"code": "target_comparison_invalid",
                                 "severity": "FAIL", "detail": problem})
        elif json_entry is not None:
            doc, error = _load_json(json_entry["path"])
            problems = []
            if error:
                findings.append({"code": "target_comparison_invalid",
                                 "severity": "FAIL",
                                 "detail": "target comparison json unreadable: %s" % error})
                doc = None
            elif not isinstance(doc, dict) or doc.get("schema") != cc.TARGET_COMPARISON_SCHEMA:
                findings.append({"code": "target_comparison_invalid",
                                 "severity": "FAIL",
                                 "detail": "target comparison json must use schema %s"
                                           % cc.TARGET_COMPARISON_SCHEMA})
                doc = None
        else:
            doc = None
        if doc is not None:
            doc_findings, target_stats = _validate_target_doc(
                doc, version, project_root, discovered["governance_dir"])
            findings.extend(doc_findings)
    result["target_comparison"] = {
        "readings": target_stats["readings"],
        "evidence": target_stats["evidence"],
        "verified": target_stats["evidence_verified"],
    }

    # ── cleanup receipt consistency ──
    cleanup_entry = None
    if len(cleanup_receipts) > 1:
        findings.append({"code": "cleanup_receipt_ambiguous", "severity": "FAIL",
                         "detail": "multiple cleanup receipts for %s: %s"
                                   % (version, [_rel(project_root, e["path"])
                                                for e in cleanup_receipts])})
    if cleanup_receipts:
        cleanup_entry = cleanup_receipts[0]
        result["files"]["cleanup_receipt"] = _rel(project_root, cleanup_entry["path"])
    else:
        findings.append({"code": "cleanup_receipt_missing", "severity": "FAIL",
                         "detail": "cleanup receipt (%s) for %s is missing; run "
                                   "closeout-cleanup --apply"
                                   % (cc.DEFAULT_CLEANUP_RECEIPT_NAME, version)})
    if cleanup_entry is not None:
        data = cleanup_entry["data"]
        if cleanup_entry.get("error") or not isinstance(data, dict):
            findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                             "detail": "cleanup receipt unreadable: %s"
                                       % (cleanup_entry.get("error") or "not an object")})
        else:
            if data.get("schema") != cc.CLEANUP_RECEIPT_SCHEMA:
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt schema must be %s"
                                           % cc.CLEANUP_RECEIPT_SCHEMA})
            if data.get("version") != version:
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt version %r != %r"
                                           % (data.get("version"), version)})
            if data.get("applied") is not True:
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt must record applied=true"})
            if data.get("hard_exclusions_untouched") is not True:
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt must declare "
                                           "hard_exclusions_untouched=true"})
            if data.get("hard_exclusions_touched"):
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt records touched hard "
                                           "exclusions: %s"
                                           % data.get("hard_exclusions_touched")})
            def list_field(key):
                value = data.get(key)
                if not isinstance(value, list):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt %s must be a list" % key})
                    return []
                return value

            deleted = list_field("deleted_temp_files")
            deleted_dirs = list_field("deleted_temp_dirs")
            deleted_local_refs = list_field("deleted_branch_refs")
            deleted_remote_refs = list_field("deleted_remote_tracking_refs")
            retained_branches = list_field("retained_branches")
            retained_reg = list_field("retained_registered_temp")
            hard_reg = list_field("hard_excluded_registered_temp")
            retained_unknown = list_field("retained_unknown_files")

            deleted_bytes_actual = 0
            for item in deleted:
                if not isinstance(item, dict):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted_temp_files item must be an object"})
                    continue
                raw_path = item.get("path")
                if not isinstance(raw_path, str) or not raw_path.strip():
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted_temp_files item missing path"})
                    continue
                rel = cc._normalize_rel(raw_path)
                if cc.is_hard_excluded(rel, context=context):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted hard-excluded path: %s" % rel})
                elif not _in_temp_scope(rel, register):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted path outside registered temp "
                                  "scope: %s" % rel})
                size = item.get("bytes")
                if (not isinstance(size, int) or isinstance(size, bool) or size < 0):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted_temp_files item has invalid "
                                  "bytes: %s" % raw_path})
                else:
                    deleted_bytes_actual += size

            for item in deleted_dirs:
                if not isinstance(item, str) or not item.strip():
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted_temp_dirs item must be a "
                                  "non-empty path string"})
                    continue
                rel = cc._normalize_rel(item)
                if cc.is_hard_excluded(rel, context=context):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted hard-excluded directory: %s"
                                  % rel})
                elif not _in_temp_scope(rel, register):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt deleted directory outside registered "
                                  "temp scope: %s" % rel})

            for item in hard_reg:
                rel = item.get("path") if isinstance(item, dict) else item
                if not isinstance(rel, str) or not rel.strip():
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt hard_excluded_registered_temp item "
                                  "missing path"})
                elif not cc.is_hard_excluded(rel, context=context):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt hard_excluded_registered_temp contains "
                                  "non-hard-excluded path: %s" % rel})

            deleted_unknown = [item.get("path") for item in retained_unknown
                               if isinstance(item, dict)
                               and item.get("deleted") is not False]
            if deleted_unknown:
                findings.append({"code": "cleanup_receipt_invalid", "severity": "FAIL",
                                 "detail": "cleanup receipt retained_unknown_files must "
                                           "record deleted=false: %s" % deleted_unknown})
            retained_unknown_paths = sorted(
                cc._normalize_rel(item.get("path"))
                for item in retained_unknown
                if isinstance(item, dict)
                and isinstance(item.get("path"), str) and item.get("path").strip())
            discovery = data.get("discovery_scan")
            if not isinstance(discovery, dict) or not isinstance(
                    discovery.get("files"), list):
                findings.append({
                    "code": "cleanup_receipt_invalid", "severity": "FAIL",
                    "detail": "cleanup receipt discovery_scan must be an object with a "
                              "files list for retained_unknown_files cross-check"})
            else:
                discovery_files = discovery.get("files") or []
                expected_unknown = sorted(
                    cc._normalize_rel(item.get("path"))
                    for item in discovery_files
                    if isinstance(item, dict)
                    and isinstance(item.get("path"), str)
                    and not item.get("registered_temp")
                    and not item.get("work_product"))
                if expected_unknown != retained_unknown_paths:
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt retained_unknown_files does not match "
                                  "discovery_scan unregistered files (receipt %d vs "
                                  "discovery %d)"
                                  % (len(retained_unknown_paths), len(expected_unknown))})
                if ("total" in discovery
                        and discovery.get("total") != len(discovery_files)):
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt discovery_scan total=%r but files "
                                  "list has %d"
                                  % (discovery.get("total"), len(discovery_files))})

            summary = data.get("summary")
            if not isinstance(summary, dict):
                findings.append({
                    "code": "cleanup_receipt_invalid", "severity": "FAIL",
                    "detail": "cleanup receipt summary must be an object"})
                summary = {}
            checks = (
                ("deleted_files", len(deleted)),
                ("deleted_bytes", deleted_bytes_actual),
                ("deleted_dirs", len(deleted_dirs)),
                ("deleted_branch_refs", len(deleted_local_refs)),
                ("deleted_remote_tracking_refs", len(deleted_remote_refs)),
                ("retained_branches", len(retained_branches)),
                ("retained_registered_temp", len(retained_reg)),
                ("retained_unknown_files", len(retained_unknown)),
                ("hard_excluded_registered_temp", len(hard_reg)),
            )
            for key, expected in checks:
                if key not in summary:
                    findings.append({
                        "code": "cleanup_receipt_invalid", "severity": "FAIL",
                        "detail": "cleanup receipt summary.%s is missing" % key})
                elif summary.get(key) != expected:
                    findings.append({"code": "cleanup_receipt_invalid",
                                     "severity": "FAIL",
                                     "detail": "cleanup receipt summary.%s=%r but "
                                               "lists yield %r"
                                               % (key, summary.get(key), expected)})

            receipt_reg = data.get("register")
            if not isinstance(receipt_reg, dict):
                findings.append({
                    "code": "cleanup_receipt_register_mismatch", "severity": "FAIL",
                    "detail": "cleanup receipt register block is missing"})
            else:
                expected_sha = None
                expected_path = None
                if register_entry is not None:
                    expected_sha = cc._sha256_file(register_entry["path"])
                    expected_path = _rel(project_root, register_entry["path"])
                receipt_sha = receipt_reg.get("sha256")
                receipt_path = receipt_reg.get("path")
                if not isinstance(receipt_sha, str) or not receipt_sha.strip():
                    findings.append({
                        "code": "cleanup_receipt_register_mismatch",
                        "severity": "FAIL",
                        "detail": "cleanup receipt register.sha256 is missing"})
                elif expected_sha is None or receipt_sha.strip().lower() != expected_sha.lower():
                    findings.append({
                        "code": "cleanup_receipt_register_mismatch",
                        "severity": "FAIL",
                        "detail": "cleanup receipt register sha256 %s != current "
                                  "register %s" % (receipt_sha, expected_sha)})
                if not isinstance(receipt_path, str) or not receipt_path.strip():
                    findings.append({
                        "code": "cleanup_receipt_register_mismatch",
                        "severity": "FAIL",
                        "detail": "cleanup receipt register.path is missing"})
                elif expected_path is None or (
                        cc._normalize_rel(receipt_path).casefold()
                        != cc._normalize_rel(expected_path).casefold()):
                    findings.append({
                        "code": "cleanup_receipt_register_mismatch",
                        "severity": "FAIL",
                        "detail": "cleanup receipt register path %s != current "
                                  "register %s" % (receipt_path, expected_path)})

    result["findings"] = findings
    result["info"] = info
    result["issue_count"] = len(findings)
    result["stats"] = {
        "version": version,
        "register_found": register is not None,
        "closeout_receipt_found": receipt_entry is not None,
        "cleanup_receipt_found": cleanup_entry is not None,
        "target_comparison_found": bool(target_entries),
        "round_branch_register_count": (
            len(register.get("round_branches") or []) if register else 0),
        "residual_branch_refs": (
            (inventory or {}).get("residual_branch_ref_count", 0)),
        "unmerged_without_disposition": (
            (inventory or {}).get("unmerged_without_disposition", 0)),
        "registered_temp_residual": temp_residual,
        "hard_excluded_temp_files": len(hard_scan["files"]),
        "target_readings": target_stats["readings"],
        "target_evidence": target_stats["evidence"],
        "target_evidence_verified": target_stats["evidence_verified"],
        "findings": len(findings),
    }
    return result
